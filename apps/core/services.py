"""
Tenant provisioning — everything a new cooperative needs to become usable.

Creating a Tenant row alone leaves the society unable to function: roles are
tenant-scoped (each society needs its own set), business rules are versioned
per tenant, and somebody has to be able to log in. `provision_tenant` does all
of it in one call.
"""
import logging
import secrets
from datetime import date

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Starting rule set for a new society. Mirrors the seed_demo defaults; the
# society admin can version and edit these afterwards.
DEFAULT_RULES = {
    "penalty": {"missed_payment_flat": "500.00", "missed_payment_rate": "0.00"},
    "loan": {
        "escalation_threshold": "100000.00",
        "default_interest_rate": "5.00",
        "default_interest_method": "flat",
        "max_term_months": 36,
    },
}


def _invite_society_admin(tenant, user, temp_password, request):
    """Send the account-setup email, reusing the member-invitation flow."""
    from django.contrib.auth.tokens import default_token_generator
    from django.urls import reverse
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    from apps.notifications.services import notify_member_invitation

    path = reverse(
        "api-v1:auth-accept-invitation",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        },
    )
    if request is not None:
        continuation_url = request.build_absolute_uri(path)
    else:
        from django.conf import settings

        host = settings.ALLOWED_HOSTS[0] if settings.ALLOWED_HOSTS else "localhost"
        scheme = "https" if not settings.DEBUG else "http"
        continuation_url = f"{scheme}://{host}{path}"

    notify_member_invitation(user, tenant, temp_password, continuation_url)


@transaction.atomic
def provision_tenant(tenant, *, created_by=None, request=None, admin=None, seed_rules=True):
    """
    Fully provision a freshly created tenant.

    Args:
        tenant: the Tenant instance to provision.
        created_by: the platform admin performing the provisioning (recorded
            as approver on the admin membership and rule set author).
        request: optional DRF request — used to build the invitation URL.
        admin: optional dict {email, first_name, last_name} for the first
            SOCIETY_ADMIN account. A temporary password is generated and the
            invitation email is sent.
        seed_rules: create version-1 TenantRuleSet with DEFAULT_RULES.

    Returns a summary dict describing what was provisioned.
    """
    from apps.users.models import MemberProfile, Membership, UserAccount
    from apps.users.rbac import ensure_tenant_roles

    result = {"roles_created": [], "rule_set_version": None, "admin_email": None, "admin_invited": False}

    # ── Tenant-scoped roles ──────────────────────────────────────────
    roles = ensure_tenant_roles(tenant)
    result["roles_created"] = sorted(roles)

    # ── Default rule set ─────────────────────────────────────────────
    if seed_rules:
        from apps.core.models import TenantRuleSet

        rule_set = TenantRuleSet.objects.create(
            tenant=tenant,
            version=1,
            active_from=date.today(),
            rules=DEFAULT_RULES,
            notes="Default rules created during society onboarding.",
            created_by=created_by,
        )
        result["rule_set_version"] = rule_set.version

    # ── First society admin ──────────────────────────────────────────
    if admin and admin.get("email"):
        email = admin["email"].strip().lower()
        first_name = (admin.get("first_name") or "").strip() or "Society"
        last_name = (admin.get("last_name") or "").strip() or "Admin"

        user, user_created = UserAccount.objects.get_or_create(
            email=email,
            defaults={"first_name": first_name, "last_name": last_name},
        )
        if user_created:
            temp_password = secrets.token_urlsafe(12)
            user.set_password(temp_password)
            user.must_change_password = True
            user.save()
        else:
            temp_password = None

        membership, membership_created = Membership.objects.get_or_create(
            tenant=tenant,
            user=user,
            defaults={
                "role": roles["SOCIETY_ADMIN"],
                "status": Membership.Status.ACTIVE,
                "approved_by": created_by,
                "approved_at": timezone.now(),
            },
        )
        MemberProfile.objects.get_or_create(
            tenant=tenant,
            user=user,
            defaults={"joined_at": timezone.now().date()},
        )

        result["admin_email"] = email
        if user_created and temp_password:
            _invite_society_admin(tenant, user, temp_password, request)
            result["admin_invited"] = True
        elif membership_created:
            # Existing account, new membership — welcome them instead.
            from apps.notifications.services import notify_membership_approved

            notify_membership_approved(membership)
            result["admin_invited"] = True

    # ── Onboarding state ─────────────────────────────────────────────
    if tenant.onboarding_state == tenant.OnboardingState.PENDING:
        tenant.onboarding_state = (
            tenant.OnboardingState.CONFIGURING if seed_rules else tenant.OnboardingState.PENDING
        )
        tenant.save(update_fields=["onboarding_state", "updated_at"])

    logger.info("Provisioned tenant %s: %s", tenant.code, result)
    return result
