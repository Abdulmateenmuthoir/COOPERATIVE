"""Background email delivery via SendLiberty (primary) or Brevo (fallback)."""
import json
import logging
import urllib.error
import urllib.request

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)

SENDLIBERTY_URL = "https://sendliberty.com/api/send"
BREVO_URL = "https://api.brevo.com/v3/smtp/email"


def _post_json(url, payload, headers):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def _send_via_sendliberty(api_key, sender, recipient, subject, text_content, html_content):
    """Send through SendLiberty's Gmail-relay API."""
    payload = {
        "from": sender,
        "to": recipient,
        "subject": subject,
        "text": text_content,
    }
    if html_content:
        payload["html"] = html_content
    headers = {"authorization": f"Bearer {api_key}"}
    # SendLiberty enforces per-key allowed origins even for server calls;
    # without an Origin header the origin is reported as 'unknown'. The env
    # var may list several comma-separated origins — the first is sent, and
    # every entry should be whitelisted on the API key in the dashboard.
    origin = getattr(settings, "SENDLIBERTY_ORIGIN", "")
    if origin:
        headers["origin"] = origin.split(",")[0].strip()
    return _post_json(SENDLIBERTY_URL, payload, headers)


def _send_via_brevo(api_key, sender_email, sender_name, recipient, subject, text_content, html_content):
    """Send through Brevo's transactional email API."""
    payload = {
        "sender": {"email": sender_email, "name": sender_name},
        "to": [{"email": recipient}],
        "subject": subject,
        "textContent": text_content,
    }
    if html_content:
        payload["htmlContent"] = html_content
    return _post_json(BREVO_URL, payload, {"api-key": api_key, "accept": "application/json"})


@shared_task(bind=True, ignore_result=True, max_retries=5)
def send_email_task(self, recipient, subject, text_content, html_content=""):
    """Send one email, retrying transient provider/network errors.

    Provider order: SendLiberty (SENDLIBERTY_API_KEY) → Brevo (BREVO_API_KEY)
    → Django EMAIL_BACKEND (console in dev, SMTP in prod).
    """
    sendliberty_key = getattr(settings, "SENDLIBERTY_API_KEY", "")
    if sendliberty_key:
        sender = getattr(settings, "SENDLIBERTY_FROM", "")
        if not sender:
            logger.error("SENDLIBERTY_FROM is required when SENDLIBERTY_API_KEY is set")
            return
        try:
            result = _send_via_sendliberty(
                sendliberty_key, sender, recipient, subject, text_content, html_content
            )
            logger.info("SendLiberty accepted email to %s result=%s", recipient, result)
            return
        except urllib.error.HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 or exc.code >= 500:
                raise self.retry(exc=exc, countdown=min(60 * (2 ** self.request.retries), 1800))
            logger.error("SendLiberty rejected email to %s (HTTP %s): %s", recipient, exc.code, response_body)
            return
        except (urllib.error.URLError, TimeoutError) as exc:
            raise self.retry(exc=exc, countdown=min(60 * (2 ** self.request.retries), 1800))

    brevo_key = getattr(settings, "BREVO_API_KEY", "")
    if not brevo_key:
        # The local console backend remains useful for development. Production
        # should set SENDLIBERTY_API_KEY (or BREVO_API_KEY).
        send_mail(subject, text_content, None, [recipient], fail_silently=False,
                  html_message=html_content or None)
        logger.info("Email sent using Django backend to %s", recipient)
        return

    sender_email = getattr(settings, "BREVO_SENDER_EMAIL", "")
    if not sender_email:
        logger.error("BREVO_SENDER_EMAIL is required when BREVO_API_KEY is set")
        return

    try:
        result = _send_via_brevo(
            brevo_key,
            sender_email,
            getattr(settings, "BREVO_SENDER_NAME", "Cooperative Management Platform"),
            recipient, subject, text_content, html_content,
        )
        logger.info("Brevo accepted email to %s message_id=%s", recipient, result.get("messageId"))
    except urllib.error.HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 429 or exc.code >= 500:
            raise self.retry(exc=exc, countdown=min(60 * (2 ** self.request.retries), 1800))
        logger.error("Brevo rejected email to %s (HTTP %s): %s", recipient, exc.code, response_body)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise self.retry(exc=exc, countdown=min(60 * (2 ** self.request.retries), 1800))
