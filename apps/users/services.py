"""
Member lifecycle services — invite creation and bulk CSV import.

Extracted from MemberCreateSerializer so the single-invite endpoint and the
bulk importer share exactly the same account/membership/profile/invite logic.
"""
import csv
import io
import logging

from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .models import MemberProfile, Membership, Role, UserAccount

logger = logging.getLogger(__name__)

MAX_IMPORT_ROWS = 500

# CSV columns the importer understands. `email`, `first_name` and
# `last_name` are required; everything else is optional.
IMPORT_FIELDS = [
    "email", "first_name", "last_name", "phone", "role_code",
    "employee_no", "payroll_no", "department", "faculty", "designation",
]
PROFILE_FIELDS = ["employee_no", "payroll_no", "department", "faculty", "designation"]


def _send_invite_email(user, tenant, temp_password, request):
    from apps.notifications.services import notify_member_invitation

    path = reverse(
        "api-v1:auth-accept-invitation",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        },
    )
    if request is not None and hasattr(request, "build_absolute_uri"):
        continuation_url = request.build_absolute_uri(path)
    else:
        from django.conf import settings

        host = settings.ALLOWED_HOSTS[0] if settings.ALLOWED_HOSTS else "localhost"
        scheme = "https" if not settings.DEBUG else "http"
        continuation_url = f"{scheme}://{host}{path}"

    notify_member_invitation(user, tenant, temp_password, continuation_url)


@transaction.atomic
def invite_member(tenant, data, request, approved_by):
    """
    Create (or reuse) a user account, their membership and member profile,
    then send the invitation email for brand-new accounts.

    `data` mirrors MemberCreateSerializer's validated fields:
    email, first_name, last_name, phone, role_code + profile fields.

    Returns the Membership. Raises ValueError/ValidationError-compatible
    exceptions for caller-side row error reporting.
    """
    import secrets

    from rest_framework import serializers

    email = data["email"].strip().lower()
    role_code = data.get("role_code") or "MEMBER"

    if Membership.objects.filter(tenant=tenant, user__email=email).exists():
        raise serializers.ValidationError("already a member of this cooperative")

    role = Role.objects.filter(code=role_code, tenant=tenant, scope=Role.Scope.TENANT).first()
    if role is None:
        # Fall back to any tenant-scoped role with this code (roles are
        # per-tenant, but older tenants may predate per-tenant roles).
        role = Role.objects.filter(code=role_code, scope=Role.Scope.TENANT).first()
    if role is None:
        raise serializers.ValidationError(f"unknown role '{role_code}'")

    user, created = UserAccount.objects.get_or_create(
        email=email,
        defaults={
            "first_name": data["first_name"],
            "last_name": data["last_name"],
            "phone": data.get("phone", ""),
        },
    )

    temp_password = None
    if created:
        temp_password = secrets.token_urlsafe(12)
        user.set_password(temp_password)
        user.must_change_password = True
        user.save()
    elif user.must_change_password:
        # Existing account that never finished setting a password (e.g. an
        # earlier invite that was never accepted). Re-issue credentials so
        # this membership isn't a dead end.
        temp_password = secrets.token_urlsafe(12)
        user.set_password(temp_password)
        user.save()

    membership = Membership.objects.create(
        tenant=tenant,
        user=user,
        role=role,
        status=Membership.Status.ACTIVE,
        approved_by=approved_by,
        approved_at=timezone.now(),
    )

    MemberProfile.objects.create(
        tenant=tenant,
        user=user,
        joined_at=timezone.now().date(),
        **{f: data.get(f, "") for f in PROFILE_FIELDS},
    )

    if temp_password:
        _send_invite_email(user, tenant, temp_password, request)
    else:
        from apps.notifications.services import notify_membership_approved

        notify_membership_approved(membership)

    return membership


def import_members_csv(tenant, uploaded_file, request, imported_by):
    """
    Bulk-invite members from an uploaded CSV file.

    Returns the TenantMemberImport audit record. Row-level failures are
    collected into `error_log` rather than aborting the whole import.
    """
    from apps.core.models import TenantMemberImport

    record = TenantMemberImport.objects.create(
        tenant=tenant,
        source_file_url=uploaded_file,
        imported_by=imported_by,
        status=TenantMemberImport.Status.PROCESSING,
    )

    try:
        # Saving the FileField above reads the upload to EOF — rewind first.
        uploaded_file.seek(0)
        raw = uploaded_file.read()
        text = raw.decode("utf-8-sig")  # tolerate BOM from Excel
        reader = csv.DictReader(io.StringIO(text))

        rows = [r for r in reader if any((v or "").strip() for v in r.values())]
        if len(rows) > MAX_IMPORT_ROWS:
            raise ValueError(f"CSV has {len(rows)} rows; the limit is {MAX_IMPORT_ROWS} per import.")

        record.total_rows = len(rows)
        errors = []

        for i, row in enumerate(rows, start=2):  # row 1 is the header
            email = (row.get("email") or "").strip()
            try:
                if not email:
                    raise ValueError("missing email")
                data = {f: (row.get(f) or "").strip() for f in IMPORT_FIELDS}
                invite_member(tenant, data, request, imported_by)
                record.successful_rows += 1
            except Exception as exc:  # noqa: BLE001 — per-row isolation is the point
                record.failed_rows += 1
                message = getattr(exc, "detail", None) or str(exc)
                errors.append({"row": i, "email": email, "error": str(message)})

        record.error_log = errors
        record.status = TenantMemberImport.Status.COMPLETED
        record.save()

        # Members are flowing in — the society has left pure configuration.
        from apps.core.onboarding import advance_onboarding

        advance_onboarding(tenant, tenant.OnboardingState.IMPORTING)

        logger.info(
            "Member import %s for tenant %s: %s ok, %s failed",
            record.id, tenant.code, record.successful_rows, record.failed_rows,
        )
        return record
    except Exception as exc:
        record.status = TenantMemberImport.Status.FAILED
        record.error_log = [{"error": str(exc)}]
        record.save()
        raise
