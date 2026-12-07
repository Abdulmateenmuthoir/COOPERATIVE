"""
Onboarding state machine for tenants.

States only ever move forward — a society that has already opened
contribution cycles must never regress to "importing" because a rule set
was edited.

    pending      → tenant shell created
    configuring  → provisioning ran (roles + default rules seeded)
    importing    → first member was invited / bulk-imported
    active       → first contribution cycle opened (society is operating)
"""
from apps.core.models import Tenant

_ORDER = [
    Tenant.OnboardingState.PENDING,
    Tenant.OnboardingState.CONFIGURING,
    Tenant.OnboardingState.IMPORTING,
    Tenant.OnboardingState.ACTIVE,
]


def advance_onboarding(tenant, target):
    """
    Move `tenant.onboarding_state` forward to `target` if it isn't already
    at or past it. Never regresses. Saves only when the state changes.
    """
    current = tenant.onboarding_state
    if _ORDER.index(target) <= _ORDER.index(current):
        return False
    tenant.onboarding_state = target
    tenant.save(update_fields=["onboarding_state", "updated_at"])
    return True
