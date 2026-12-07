"""
Shared RBAC catalog — the canonical permission and role definitions.

Both `seed_demo` and the tenant provisioning service need the same catalog,
so it lives here rather than inside a management command.

The canonical permission catalog comes from the PRD (section 7.4). The
officer-read endpoints and loan decisions are gated on these codes; the rest
of the API still gates on role codes, so the `manage_*` entries are
documentation for now.
"""
from django.db import transaction

# (code, module, description)
PERMISSIONS = [
    ("view_financials", "contributions", "View financial summaries and balances"),
    ("record_contributions", "contributions", "Record and confirm contributions"),
    ("manage_contribution_plans", "contributions", "Create and edit contribution plans"),
    ("apply_penalties", "contributions", "Apply or waive contribution penalties"),
    ("view_loans", "loans", "View loan applications and contracts"),
    ("approve_loans", "loans", "Approve or reject loan applications"),
    ("manage_loan_products", "loans", "Configure loan rule packages"),
    ("prepare_deductions", "schedules", "Generate and export bursary deduction schedules"),
    ("view_reports", "reports", "View and export financial reports"),
    ("manage_members", "users", "Add, approve and suspend members"),
    ("manage_roles", "users", "Assign roles and permission overrides"),
    ("manage_tenant_settings", "core", "Edit society branding, settings and rules"),
]

ALL_PERMISSION_CODES = [p[0] for p in PERMISSIONS]

# role_code -> (name, scope, permission_codes)
ROLES = {
    "SUPER_ADMIN": ("Platform Administrator", "platform", ALL_PERMISSION_CODES),
    "SOCIETY_ADMIN": ("President", "tenant", ALL_PERMISSION_CODES),
    "EXECUTIVE": ("Treasurer / Executive", "tenant", [
        "view_financials", "record_contributions", "apply_penalties",
        "view_loans", "approve_loans", "prepare_deductions", "view_reports",
    ]),
    "COMMITTEE_MEMBER": ("Committee Member", "tenant", ["view_financials", "view_loans", "view_reports"]),
    "MEMBER": ("Member", "tenant", []),
}

TENANT_ROLE_CODES = [code for code, (_, scope, _) in ROLES.items() if scope == "tenant"]


@transaction.atomic
def ensure_permissions():
    """Create any missing Permission rows from the catalog. Returns {code: obj}."""
    from .models import Permission

    perms = {}
    for code, module, description in PERMISSIONS:
        perm, _ = Permission.objects.get_or_create(
            code=code, defaults={"module": module, "description": description}
        )
        perms[code] = perm
    return perms


@transaction.atomic
def ensure_tenant_roles(tenant):
    """
    Create the standard tenant-scoped roles for a society.

    Roles are tenant-scoped rows, so every new cooperative needs its own set
    before members can be created or invited. Idempotent — safe to call on an
    existing tenant to top up missing roles.

    Returns {role_code: Role} for the tenant-scoped roles.
    """
    from .models import Role

    perms = ensure_permissions()
    roles = {}
    for role_code in TENANT_ROLE_CODES:
        name, scope, perm_codes = ROLES[role_code]
        role, _ = Role.objects.get_or_create(
            code=role_code,
            tenant=tenant,
            defaults={"name": name, "scope": scope},
        )
        role.permissions.set([perms[p] for p in perm_codes])
        roles[role_code] = role
    return roles
