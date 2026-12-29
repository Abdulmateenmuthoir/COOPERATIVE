"""
Contributions business logic — cycle generation, confirmation, and penalty calculation.
"""
import logging
from decimal import Decimal

from django.db import models, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def _create_regular_cycle_entry(cycle, profile, default_plan):
    """Create one regular entry when this member is in scope for the cycle."""
    from datetime import date
    from apps.contributions.models import ContributionEntry, MemberContributionAgreement

    period_date = date(cycle.cycle_year, cycle.cycle_month, 1)
    if profile.contribution_start_date and period_date < profile.contribution_start_date:
        return False

    if ContributionEntry.objects.filter(
        tenant=cycle.tenant,
        cycle=cycle,
        member_profile=profile,
        entry_type=ContributionEntry.EntryType.REGULAR,
    ).exists():
        return False

    agreement = MemberContributionAgreement.objects.filter(
        tenant=cycle.tenant,
        member_profile=profile,
        plan=default_plan,
        effective_from__lte=period_date,
    ).filter(
        models.Q(effective_to__isnull=True) | models.Q(effective_to__gte=period_date)
    ).order_by("-effective_from").first()

    ContributionEntry.objects.create(
        tenant=cycle.tenant,
        cycle=cycle,
        member_profile=profile,
        entry_type=ContributionEntry.EntryType.REGULAR,
        amount_due=agreement.amount if agreement else default_plan.amount_fixed,
        contribution_agreement=agreement,
        policy_version=agreement.policy_version if agreement else default_plan.policy_version,
        rule_snapshot={
            "minimum_amount": str(default_plan.minimum_amount) if default_plan.minimum_amount is not None else None,
            "qualifying_membership_months": default_plan.qualifying_membership_months,
            "qualifying_periods": default_plan.qualifying_periods,
            "minimum_paid_periods": default_plan.minimum_paid_periods,
            "minimum_paid_percentage": str(default_plan.minimum_paid_percentage) if default_plan.minimum_paid_percentage is not None else None,
            "grace_period_days": default_plan.grace_period_days,
            "withdrawal_policy": default_plan.withdrawal_policy,
        },
        status=ContributionEntry.Status.PENDING,
    )
    return True


@transaction.atomic
def ensure_member_current_cycle_entry(profile):
    """Add a newly active member to the current cycle if it is still open."""
    from django.utils import timezone
    from apps.contributions.models import ContributionCycle, ContributionPlan
    from apps.users.models import Membership, MemberProfile

    if profile.employment_status != MemberProfile.EmploymentStatus.ACTIVE:
        return False
    if not Membership.objects.filter(
        tenant=profile.tenant, user=profile.user, status=Membership.Status.ACTIVE
    ).exists():
        return False

    today = timezone.localdate()
    current_cycle = ContributionCycle.objects.filter(
        tenant=profile.tenant,
        cycle_year=today.year,
        cycle_month=today.month,
    ).first()

    if not profile.contribution_start_date:
        from datetime import date
        from apps.core.models import TenantSettings

        tenant_settings, _ = TenantSettings.objects.get_or_create(tenant=profile.tenant)
        start_year, start_month = today.year, today.month
        start_next_month = (
            tenant_settings.new_member_contribution_start == "next_month"
            or (
                current_cycle
                and current_cycle.status != ContributionCycle.Status.OPEN
            )
        )
        if start_next_month:
            start_month += 1
            if start_month == 13:
                start_month, start_year = 1, start_year + 1
        profile.contribution_start_date = date(start_year, start_month, 1)
        profile.save(update_fields=["contribution_start_date", "updated_at"])

    if not current_cycle or current_cycle.status != ContributionCycle.Status.OPEN:
        return False
    cycle = current_cycle

    default_plan = ContributionPlan.objects.filter(
        tenant=profile.tenant,
        is_default=True,
        effective_to__isnull=True,
        effective_from__lte=today,
    ).first()
    if not default_plan:
        logger.warning("No active default contribution plan for tenant %s", profile.tenant.code)
        return False

    return _create_regular_cycle_entry(cycle, profile, default_plan)


def generate_cycle_entries(cycle):
    """
    Generate ContributionEntry records for all active members in the cycle's tenant.
    Called when a new ContributionCycle is created or manually triggered.

    Each active member gets a PENDING entry with amount_due set from their
    contribution plan (or the tenant's default plan).
    """
    from apps.contributions.models import ContributionPlan
    from apps.users.models import MemberProfile, Membership

    tenant = cycle.tenant

    # Get the active default contribution plan
    default_plan = ContributionPlan.objects.filter(
        tenant=tenant, is_default=True, effective_to__isnull=True
    ).first()

    if not default_plan:
        logger.warning(f"No active default contribution plan for tenant {tenant.code}")
        return 0

    # Get all active member profiles
    active_memberships = Membership.objects.filter(
        tenant=tenant, status=Membership.Status.ACTIVE
    ).select_related("user")

    active_member_profiles = MemberProfile.objects.filter(
        tenant=tenant,
        user__in=[m.user for m in active_memberships],
        employment_status=MemberProfile.EmploymentStatus.ACTIVE,
    )

    entries_created = 0
    for profile in active_member_profiles:
        if _create_regular_cycle_entry(cycle, profile, default_plan):
            entries_created += 1

    logger.info(f"Generated {entries_created} contribution entries for {tenant.code} {cycle.period_display}")
    return entries_created


@transaction.atomic
def confirm_contribution(entry, amount_received, confirmed_by, source_reference=""):
    """
    Confirm a contribution entry and update the member's financial ledger.

    This is called when the bursary confirms that a deduction was processed.
    """
    from apps.contributions.models import FinancialLedger, LedgerAccount

    entry.amount_received = amount_received
    entry.source_reference = source_reference
    entry.confirmed_by = confirmed_by
    entry.confirmed_at = timezone.now()

    if amount_received >= entry.amount_due:
        entry.status = entry.Status.CONFIRMED
    elif amount_received > 0:
        entry.status = entry.Status.PARTIAL
    else:
        entry.status = entry.Status.MISSED

    entry.save()

    # Create ledger entry
    if amount_received > 0:
        # Get current balance
        last_ledger = FinancialLedger.objects.filter(
            tenant=entry.tenant, member_profile=entry.member_profile
        ).order_by("-posted_at").first()

        current_balance = last_ledger.balance_after if last_ledger else Decimal("0.00")

        account = LedgerAccount.objects.get(tenant=entry.tenant, code="savings")
        last_account_entry = FinancialLedger.objects.filter(
            tenant=entry.tenant, member_profile=entry.member_profile, account=account
        ).order_by("-posted_at", "-id").first()
        account_balance = last_account_entry.account_balance_after if last_account_entry else Decimal("0.00")

        event_type = FinancialLedger.EventType.CONTRIBUTION_CREDIT
        if entry.entry_type == entry.EntryType.EXTRA:
            event_type = FinancialLedger.EventType.EXTRA_CONTRIBUTION

        FinancialLedger.objects.create(
            tenant=entry.tenant,
            member_profile=entry.member_profile,
            account=account,
            event_type=event_type,
            description=f"Contribution for {entry.cycle.period_display}",
            source_table="ContributionEntry",
            source_id=str(entry.id),
            external_reference=source_reference,
            credit=amount_received,
            balance_after=current_balance + amount_received,
            account_received=amount_received,
            account_balance_after=account_balance + amount_received,
        )

    # Payment claims still waiting on this entry are moot — the payment was
    # recorded directly by an officer, or confirmed through another claim.
    from apps.contributions.models import ContributionClaim

    for claim in entry.claims.filter(status=ContributionClaim.Status.SUBMITTED):
        claim.status = ContributionClaim.Status.CANCELLED
        claim.reviewed_by = confirmed_by
        claim.reviewed_at = timezone.now()
        claim.review_note = "Recorded directly by an officer."
        claim.save(
            update_fields=[
                "status", "reviewed_by", "reviewed_at", "review_note", "updated_at"
            ]
        )
        _notify_claim_closed(claim)

    return entry


@transaction.atomic
def bulk_confirm_contributions(cycle, confirmed_by, entries_data=None):
    """
    Bulk confirm all pending contributions in a cycle.

    entries_data: optional list of dicts with member_profile_id and amount_received.
    If not provided, confirms all entries at their amount_due.
    """
    from apps.contributions.models import ContributionEntry

    entries = ContributionEntry.objects.filter(
        tenant=cycle.tenant, cycle=cycle, status=ContributionEntry.Status.PENDING
    )

    confirmed_count = 0
    if entries_data:
        # Only the entries named in entries_data are confirmed; anything else
        # stays pending. An entries_data entry may override amount_received,
        # otherwise the entry is confirmed at its amount_due.
        wanted = {
            str(d.get("member_profile_id")): d
            for d in entries_data
            if d.get("member_profile_id") is not None
        }
        for entry in entries:
            data = wanted.get(str(entry.member_profile_id))
            if data is None:
                continue
            raw_amount = data.get("amount_received")
            amount = Decimal(str(raw_amount)) if raw_amount is not None else entry.amount_due
            confirm_contribution(entry, amount, confirmed_by)
            confirmed_count += 1
    else:
        for entry in entries:
            confirm_contribution(entry, entry.amount_due, confirmed_by)
            confirmed_count += 1

    # Close the cycle only once no pending entries remain — confirming a
    # subset, or confirming nothing at all, must not close it.
    has_pending = ContributionEntry.objects.filter(
        tenant=cycle.tenant,
        cycle=cycle,
        status=ContributionEntry.Status.PENDING,
    ).exists()
    if not has_pending and cycle.status != cycle.Status.CLOSED:
        cycle.status = cycle.Status.CLOSED
        cycle.closed_at = timezone.now()
        cycle.save(update_fields=["status", "closed_at", "updated_at"])

    return confirmed_count


@transaction.atomic
def apply_penalty(member_profile, cycle, penalty_type, amount, reason):
    """
    Apply a penalty to a member and record it in the ledger.
    """
    from apps.contributions.models import FinancialLedger, LedgerAccount, PenaltyEntry

    penalty = PenaltyEntry.objects.create(
        tenant=member_profile.tenant,
        member_profile=member_profile,
        cycle=cycle,
        penalty_type=penalty_type,
        amount=amount,
        reason=reason,
        status=PenaltyEntry.Status.APPLIED,
    )

    # Update ledger
    last_ledger = FinancialLedger.objects.filter(
        tenant=member_profile.tenant, member_profile=member_profile
    ).order_by("-posted_at").first()

    current_balance = last_ledger.balance_after if last_ledger else Decimal("0.00")

    account = LedgerAccount.objects.get(tenant=member_profile.tenant, code="savings")
    last_account_entry = FinancialLedger.objects.filter(
        tenant=member_profile.tenant, member_profile=member_profile, account=account
    ).order_by("-posted_at", "-id").first()
    account_balance = last_account_entry.account_balance_after if last_account_entry else Decimal("0.00")

    FinancialLedger.objects.create(
        tenant=member_profile.tenant,
        member_profile=member_profile,
        account=account,
        event_type=FinancialLedger.EventType.PENALTY_DEBIT,
        description=f"Penalty: {reason}",
        source_table="PenaltyEntry",
        source_id=str(penalty.id),
        debit=amount,
        balance_after=current_balance - amount,
        account_withdrawn=amount,
        account_balance_after=account_balance - amount,
    )

    return penalty


def check_and_apply_penalties(cycle):
    """
    After a cycle is closed, check for missed contributions and apply
    penalties according to the tenant's rule set.
    """
    from apps.contributions.models import ContributionEntry, PenaltyEntry
    from apps.core.models import TenantRuleSet

    tenant = cycle.tenant

    # Get active rule set
    rule_set = TenantRuleSet.objects.filter(
        tenant=tenant, active_to__isnull=True
    ).first()

    if not rule_set or not rule_set.rules.get("penalty"):
        return 0

    penalty_config = rule_set.rules["penalty"]
    penalty_rate = Decimal(str(penalty_config.get("missed_payment_rate", "0.00")))
    penalty_flat = Decimal(str(penalty_config.get("missed_payment_flat", "0.00")))

    # Find missed entries
    missed_entries = ContributionEntry.objects.filter(
        tenant=tenant, cycle=cycle, status=ContributionEntry.Status.MISSED
    )

    penalties_applied = 0
    for entry in missed_entries:
        # Check if penalty already applied
        existing = PenaltyEntry.objects.filter(
            tenant=tenant,
            member_profile=entry.member_profile,
            cycle=cycle,
        ).exists()

        if not existing:
            # Calculate penalty amount
            if penalty_rate > 0:
                penalty_amount = entry.amount_due * penalty_rate
            else:
                penalty_amount = penalty_flat

            if penalty_amount > 0:
                apply_penalty(
                    member_profile=entry.member_profile,
                    cycle=cycle,
                    penalty_type=PenaltyEntry.PenaltyType.MISSED_PAYMENT,
                    amount=penalty_amount,
                    reason=f"Missed contribution for {cycle.period_display}",
                )
                penalties_applied += 1

    return penalties_applied


def get_member_balance(member_profile):
    """Get a member's current financial balance from the ledger."""
    from apps.contributions.models import FinancialLedger

    last_entry = FinancialLedger.objects.filter(
        tenant=member_profile.tenant, member_profile=member_profile
    ).order_by("-posted_at").first()

    return last_entry.balance_after if last_entry else Decimal("0.00")


def get_member_contribution_summary(member_profile):
    """Get a summary of a member's contributions across all cycles."""
    from django.db.models import Count, Q, Sum

    from apps.contributions.models import ContributionEntry

    entries = ContributionEntry.objects.filter(
        tenant=member_profile.tenant,
        member_profile=member_profile,
        entry_type=ContributionEntry.EntryType.REGULAR,
    )

    summary = entries.aggregate(
        total_cycles=Count("id"),
        total_due=Sum("amount_due"),
        total_received=Sum("amount_received"),
        confirmed_count=Count("id", filter=Q(status=ContributionEntry.Status.CONFIRMED)),
        missed_count=Count("id", filter=Q(status=ContributionEntry.Status.MISSED)),
    )

    return {
        "total_cycles": summary["total_cycles"] or 0,
        "total_due": summary["total_due"] or Decimal("0.00"),
        "total_received": summary["total_received"] or Decimal("0.00"),
        "confirmed_count": summary["confirmed_count"] or 0,
        "missed_count": summary["missed_count"] or 0,
        "current_balance": get_member_balance(member_profile),
        "compulsory_balance": sum(
            ContributionEntry.objects.filter(
                tenant=member_profile.tenant,
                member_profile=member_profile,
                entry_type=ContributionEntry.EntryType.REGULAR,
                status__in=[ContributionEntry.Status.CONFIRMED, ContributionEntry.Status.PARTIAL],
            ).values_list("amount_received", flat=True),
            Decimal("0.00"),
        ),
    }


# ─── Payment claims ────────────────────────────────────────────────────
#
# Members self-report contribution payments; officers confirm or reject.
# A claim never writes to the ledger itself — confirmation goes through
# confirm_contribution so the entry, ledger and claim stay consistent.

CLAIMABLE_ENTRY_STATUSES = {
    "pending", "partial", "missed", "late",
}

OFFCER_ROLE_CODES = ("SOCIETY_ADMIN", "EXECUTIVE")


def _officer_users(tenant):
    """Active users holding a society-admin or executive membership."""
    from apps.users.models import Membership, UserAccount

    return UserAccount.objects.filter(
        memberships__tenant=tenant,
        memberships__status=Membership.Status.ACTIVE,
        memberships__role__code__in=OFFCER_ROLE_CODES,
    ).distinct()


def _notify_claim_submitted(claim):
    from apps.notifications.services import send_notification
    from apps.notifications.models import Notification

    member_name = claim.member_profile.user.full_name
    period = claim.entry.cycle.period_display
    for officer in _officer_users(claim.tenant):
        send_notification(
            user=officer,
            title="Contribution payment claim",
            message=(
                f"{member_name} reports paying ₦{claim.amount} for {period}."
                + (f" Reference: {claim.reference}." if claim.reference else "")
            ),
            notification_type=Notification.NotificationType.INFO,
            context_data={
                "kind": "contribution_claim",
                "claim_id": str(claim.id),
            },
            tenant=claim.tenant,
        )


def _notify_claim_reviewed(claim):
    from apps.notifications.services import send_notification
    from apps.notifications.models import Notification

    period = claim.entry.cycle.period_display
    if claim.status == claim.Status.CONFIRMED:
        title = "Contribution claim confirmed"
        message = f"Your ₦{claim.amount} payment for {period} was confirmed."
        ntype = Notification.NotificationType.SUCCESS
    elif claim.status == claim.Status.REJECTED:
        title = "Contribution claim rejected"
        message = f"Your ₦{claim.amount} payment claim for {period} was rejected."
        if claim.review_note:
            message = f"{message} Reason: {claim.review_note}"
        ntype = Notification.NotificationType.ERROR
    else:
        # Cancelled — the entry was recorded directly by an officer.
        title = "Contribution claim closed"
        message = (
            f"Your payment claim for {period} was closed because the "
            "contribution was recorded directly."
        )
        ntype = Notification.NotificationType.INFO

    send_notification(
        user=claim.member_profile.user,
        title=title,
        message=message,
        notification_type=ntype,
        context_data={
            "kind": "contribution_claim_review",
            "claim_id": str(claim.id),
        },
        tenant=claim.tenant,
    )


def _notify_claim_closed(claim):
    """Member-facing notice when a pending claim is auto-cancelled."""
    _notify_claim_reviewed(claim)


@transaction.atomic
def submit_claim(*, entry, member_profile, user, amount, reference="", note="", receipt=None):
    """
    Create a payment claim for a contribution entry.

    Only the entry's own member may claim, only while the entry is still
    open (pending/partial/missed/late), and only one open claim per entry.
    """
    from rest_framework import serializers

    from apps.contributions.models import ContributionClaim

    if entry.member_profile_id != member_profile.id:
        raise serializers.ValidationError("You can only claim your own contributions.")
    if entry.status not in CLAIMABLE_ENTRY_STATUSES:
        raise serializers.ValidationError(
            "This contribution is already recorded and cannot be claimed."
        )
    if amount is None or amount <= 0:
        raise serializers.ValidationError("Claim amount must be greater than zero.")
    if ContributionClaim.objects.filter(
        tenant=entry.tenant, entry=entry, status=ContributionClaim.Status.SUBMITTED
    ).exists():
        raise serializers.ValidationError(
            "You already have a payment claim awaiting review for this contribution."
        )

    claim = ContributionClaim.objects.create(
        tenant=entry.tenant,
        entry=entry,
        member_profile=member_profile,
        amount=amount,
        reference=reference or "",
        receipt=receipt,
        note=note or "",
    )
    _notify_claim_submitted(claim)
    return claim


@transaction.atomic
def cancel_claim(claim, user):
    """Member withdraws their own still-submitted claim."""
    from rest_framework import serializers

    from apps.contributions.models import ContributionClaim

    if claim.member_profile.user_id != user.id:
        raise serializers.ValidationError("You can only cancel your own claims.")
    if claim.status != ContributionClaim.Status.SUBMITTED:
        raise serializers.ValidationError("This claim can no longer be cancelled.")

    claim.status = ContributionClaim.Status.CANCELLED
    claim.reviewed_at = timezone.now()
    claim.save(update_fields=["status", "reviewed_at", "updated_at"])
    return claim


@transaction.atomic
def review_claim(claim, reviewer, approve, review_note=""):
    """
    Officer confirms or rejects a submitted claim.

    Confirming records the payment through confirm_contribution — the same
    path as a direct confirmation — so ledger entries stay identical
    regardless of how the payment was reported.
    """
    from rest_framework import serializers

    from apps.contributions.models import ContributionClaim

    if claim.status != ContributionClaim.Status.SUBMITTED:
        raise serializers.ValidationError("This claim has already been reviewed.")

    if not approve:
        claim.status = ContributionClaim.Status.REJECTED
        claim.review_note = review_note or ""
    else:
        # The entry may have been confirmed directly while the claim sat in
        # the queue — close the claim instead of double-recording.
        if claim.entry.status == "confirmed":
            claim.status = ContributionClaim.Status.CANCELLED
            claim.review_note = "Contribution was already recorded."
        else:
            claim.status = ContributionClaim.Status.CONFIRMED
            claim.review_note = review_note or ""

    claim.reviewed_by = reviewer
    claim.reviewed_at = timezone.now()
    claim.save(
        update_fields=[
            "status", "reviewed_by", "reviewed_at", "review_note", "updated_at"
        ]
    )

    if claim.status == ContributionClaim.Status.CONFIRMED:
        confirm_contribution(
            entry=claim.entry,
            amount_received=claim.amount,
            confirmed_by=reviewer,
            source_reference=claim.reference or "",
        )

    _notify_claim_reviewed(claim)
    return claim
