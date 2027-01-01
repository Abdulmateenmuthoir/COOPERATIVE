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
    "member_no", "employee_no", "payroll_no", "department", "faculty", "designation",
    "contribution_start_mode",
]
PROFILE_FIELDS = ["member_no", "employee_no", "payroll_no", "department", "faculty", "designation"]


def _send_invite_email(user, tenant, temp_password, request):
    from apps.notifications.services import notify_member_invitation

    # The link lands on the frontend's /accept-invitation page, which calls
    # the JSON endpoint at /api/v1/auth/accept-invitation/.
    from django.conf import settings

    continuation_url = (
        f"{settings.FRONTEND_URL}/accept-invitation"
        f"?uid={urlsafe_base64_encode(force_bytes(user.pk))}"
        f"&token={default_token_generator.make_token(user)}"
    )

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

    from datetime import date
    from apps.core.models import TenantSettings

    joined_at = timezone.localdate()
    start_mode = data.get("contribution_start_mode") or "society_default"
    if start_mode == "society_default":
        settings_obj, _ = TenantSettings.objects.get_or_create(tenant=tenant)
        start_mode = settings_obj.new_member_contribution_start

    start_month = joined_at.month + (1 if start_mode == "next_month" else 0)
    start_year = joined_at.year
    if start_month == 13:
        start_month = 1
        start_year += 1

    # Once a cycle has entered processing or is closed, it is too late to add
    # a new member safely. Start them with the next cycle instead of silently
    # creating an unreviewable arrears entry.
    from apps.contributions.models import ContributionCycle
    current_cycle = ContributionCycle.objects.filter(
        tenant=tenant, cycle_year=joined_at.year, cycle_month=joined_at.month
    ).first()
    if (
        start_mode == "joining_month"
        and current_cycle
        and current_cycle.status != ContributionCycle.Status.OPEN
    ):
        start_month += 1
        if start_month == 13:
            start_month = 1
            start_year += 1

    contribution_start_date = date(start_year, start_month, 1)
    profile = MemberProfile.objects.create(
        tenant=tenant,
        user=user,
        joined_at=joined_at,
        contribution_start_date=contribution_start_date,
        **{f: data.get(f, "") for f in PROFILE_FIELDS},
    )

    # A member admitted after an open cycle was generated still needs an entry
    # in that cycle when their selected start period is the current month.
    from apps.contributions.services import ensure_member_current_cycle_entry
    ensure_member_current_cycle_entry(profile)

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
