"""
Tenant provisioning — everything a new cooperative needs to become usable.

Creating a Tenant row alone leaves the society unable to function: roles are
tenant-scoped (each society needs its own set), business rules are versioned
per tenant, and somebody has to be able to log in. `provision_tenant` does all
of it in one call.
"""
import logging
from datetime import date

from django.db import transaction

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
        from apps.users.services import invite_member

        email = admin["email"].strip().lower()
        membership = invite_member(
            tenant=tenant,
            data={
                "email": email,
                "first_name": (admin.get("first_name") or "").strip() or "Society",
                "last_name": (admin.get("last_name") or "").strip() or "Admin",
                "role_code": "SOCIETY_ADMIN",
            },
            request=request,
            approved_by=created_by,
        )

        result["admin_email"] = email
        # invite_member sends the setup email for new accounts and for
        # existing accounts still holding an unaccepted temporary password.
        result["admin_invited"] = True
        result["admin_membership_id"] = str(membership.id)

    # ── Onboarding state ─────────────────────────────────────────────
    from apps.core.onboarding import advance_onboarding

    if seed_rules:
        advance_onboarding(tenant, tenant.OnboardingState.CONFIGURING)

    logger.info("Provisioned tenant %s: %s", tenant.code, result)
    return result
