"""
Contributions app — Models for the source-deduction contribution engine.

This is the most critical module in the platform. It handles:
- Contribution plans (fixed + extra)
- Monthly contribution cycles
- Per-member contribution entries
- Penalty tracking for missed contributions
- Financial ledger (immutable member-visible history)
- Financial adjustments (controlled corrections)
"""
from decimal import Decimal

from django.db import models

from common.models import TenantScopedModel


class ContributionPlan(TenantScopedModel):
    """
    Defines the recurring contribution configuration for a society.
    A tenant can have multiple plans (e.g., different tiers), but typically
    has one active default plan.
    """

    plan_name = models.CharField(max_length=100, help_text="Name of the contribution plan (e.g., 'Standard Monthly')")
    amount_fixed = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Fixed monthly contribution amount deducted from salary.",
    )
    allows_extra = models.BooleanField(
        default=True,
        help_text="Whether members can make voluntary extra contributions on top of the fixed amount.",
    )
    is_default = models.BooleanField(
        default=False, help_text="Whether this is the default plan for new members."
    )
    effective_from = models.DateField(help_text="Date from which this plan is effective.")
    effective_to = models.DateField(
        null=True, blank=True, help_text="Date until which this plan is effective. Null = currently active."
    )
    description = models.TextField(blank=True, default="")
    minimum_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    qualifying_membership_months = models.PositiveIntegerField(null=True, blank=True)
    qualifying_periods = models.PositiveIntegerField(null=True, blank=True)
    minimum_paid_periods = models.PositiveIntegerField(null=True, blank=True)
    minimum_paid_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    grace_period_days = models.PositiveIntegerField(default=0)
    withdrawal_policy = models.CharField(max_length=30, default="exit_only")
    policy_version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-effective_from"]

    def __str__(self):
        return f"{self.tenant.code}: {self.plan_name} (₦{self.amount_fixed})"

    @property
    def is_active(self):
        from django.utils import timezone
        today = timezone.now().date()
        if self.effective_to:
            return self.effective_from <= today <= self.effective_to
        return self.effective_from <= today


class ContributionCycle(TenantScopedModel):
    """
    Represents a monthly contribution processing period.
    Each cycle corresponds to one month's deductions.

    Lifecycle: open → processing → closed
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PROCESSING = "processing", "Processing"
        CLOSED = "closed", "Closed"

    cycle_month = models.PositiveSmallIntegerField(help_text="Month number (1-12)")
    cycle_year = models.PositiveIntegerField(help_text="Year (e.g., 2026)")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN, db_index=True)
    generated_by = models.ForeignKey(
        "users.UserAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_cycles",
    )
    generated_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")

    class Meta:
        unique_together = [("tenant", "cycle_month", "cycle_year")]
        ordering = ["-cycle_year", "-cycle_month"]

    def __str__(self):
        return f"{self.tenant.code}: {self.cycle_year}-{self.cycle_month:02d} ({self.status})"

    @property
    def period_display(self):
        import calendar
        month_name = calendar.month_name[self.cycle_month]
        return f"{month_name} {self.cycle_year}"


class ContributionEntry(TenantScopedModel):
    """
    Per-member contribution record for a specific cycle.
    Tracks what was due, what was received, and the current status.
    """

    class EntryType(models.TextChoices):
        REGULAR = "regular", "Regular Contribution"
        EXTRA = "extra", "Extra/Voluntary Contribution"
        ADJUSTMENT = "adjustment", "Manual Adjustment"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        MISSED = "missed", "Missed"
        PARTIAL = "partial", "Partially Received"
        LATE = "late", "Late"
        REVERSED = "reversed", "Reversed"
        ADJUSTED = "adjusted", "Adjusted"

    cycle = models.ForeignKey(ContributionCycle, on_delete=models.CASCADE, related_name="entries")
    member_profile = models.ForeignKey(
        "users.MemberProfile",
        on_delete=models.CASCADE,
        related_name="contribution_entries",
    )
    entry_type = models.CharField(max_length=20, choices=EntryType.choices, default=EntryType.REGULAR)
    amount_due = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00"),
        help_text="Amount expected from the member for this cycle.",
    )
    amount_received = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00"),
        help_text="Amount actually received/confirmed from bursary.",
    )
    source_reference = models.CharField(
        max_length=200, blank=True, default="",
        help_text="Bursary reference or deduction schedule ID.",
    )
    contribution_agreement = models.ForeignKey(
        "contributions.MemberContributionAgreement", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="entries",
    )
    policy_version = models.PositiveIntegerField(default=1)
    rule_snapshot = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    confirmed_by = models.ForeignKey(
        "users.UserAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_entries",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-cycle__cycle_year", "-cycle__cycle_month"]

    def __str__(self):
        return f"{self.member_profile.user.email}: ₦{self.amount_due} ({self.status})"


class PenaltyEntry(TenantScopedModel):
    """
    Penalty applied for missed or late contributions.
    Penalty amounts are determined by the tenant's rule set.
    """

    class PenaltyType(models.TextChoices):
        LATE_PAYMENT = "late_payment", "Late Payment"
        MISSED_PAYMENT = "missed_payment", "Missed Payment"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPLIED = "applied", "Applied to Ledger"
        WAIVED = "waived", "Waived"

    member_profile = models.ForeignKey(
        "users.MemberProfile",
        on_delete=models.CASCADE,
        related_name="penalty_entries",
    )
    cycle = models.ForeignKey(
        ContributionCycle, on_delete=models.CASCADE, related_name="penalties"
    )
    penalty_type = models.CharField(max_length=30, choices=PenaltyType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.TextField(help_text="Explanation of why the penalty was applied.")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    waived_by = models.ForeignKey(
        "users.UserAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="waived_penalties",
    )
    waived_reason = models.TextField(blank=True, default="")

    def __str__(self):
        return f"Penalty: {self.member_profile.user.email} ₦{self.amount} ({self.penalty_type})"


class LedgerAccount(TenantScopedModel):
    """A tenant-configured member ledger category."""

    class Category(models.TextChoices):
        SAVINGS = "savings", "Savings"
        LOANS = "loans", "Loans"
        LAND_ACCOUNT = "land_account", "Land account"
        SHARE_INVESTMENTS = "share_investments", "Share investments"
        SPECIAL_DEPOSITS = "special_deposits", "Special deposits"
        CUSTOM = "custom", "Custom account"

    code = models.SlugField(max_length=50)
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=30, choices=Category.choices)
    is_active = models.BooleanField(default=True)
    member_visible = models.BooleanField(default=True)
    is_system = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=100)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_ledger_account_tenant_code"),
        ]

    def __str__(self):
        return f"{self.tenant.code}: {self.name}"


class FinancialLedger(TenantScopedModel):
    """
    Immutable, member-visible financial history.
    Every contribution, penalty, loan disbursement, and repayment
    creates a ledger entry. This is the single source of truth
    for a member's financial position.

    Ledger entries are APPEND-ONLY. Corrections are made via
    FinancialAdjustment entries that create new ledger records.
    """

    class EventType(models.TextChoices):
        CONTRIBUTION_CREDIT = "contribution_credit", "Contribution Credit"
        EXTRA_CONTRIBUTION = "extra_contribution", "Extra Contribution"
        PENALTY_DEBIT = "penalty_debit", "Penalty Debit"
        LOAN_DISBURSEMENT = "loan_disbursement", "Loan Disbursement"
        LOAN_REPAYMENT = "loan_repayment", "Loan Repayment"
        ADJUSTMENT_CREDIT = "adjustment_credit", "Adjustment Credit"
        ADJUSTMENT_DEBIT = "adjustment_debit", "Adjustment Debit"
        ACCOUNT_RECEIPT = "account_receipt", "Account Receipt"
        ACCOUNT_WITHDRAWAL = "account_withdrawal", "Account Withdrawal"
        SHARE_INVESTMENT = "share_investment", "Share Investment"

    member_profile = models.ForeignKey(
        "users.MemberProfile",
        on_delete=models.CASCADE,
        related_name="ledger_entries",
    )
    account = models.ForeignKey(
        LedgerAccount,
        on_delete=models.PROTECT,
        related_name="entries",
    )
    event_type = models.CharField(max_length=30, choices=EventType.choices, db_index=True)
    description = models.CharField(max_length=500, blank=True, default="")
    reference_number = models.CharField(max_length=40, blank=True, default="", db_index=True)
    external_reference = models.CharField(max_length=200, blank=True, default="")

    # Link to source record
    source_table = models.CharField(max_length=100, help_text="Model name that generated this entry.")
    source_id = models.CharField(max_length=255, help_text="PK of the source record.")

    # Double-entry style
    debit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    credit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    balance_after = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text="Member's total balance after this entry.",
    )
    account_received = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    account_withdrawn = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    account_balance_after = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    posted_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-posted_at"]
        indexes = [
            models.Index(fields=["tenant", "member_profile", "-posted_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "reference_number"],
                condition=~models.Q(reference_number=""),
                name="uniq_financial_ledger_tenant_reference",
            ),
        ]

    def __str__(self):
        return f"{self.member_profile.user.email}: {self.event_type} ₦{self.credit - self.debit}"

    def save(self, *args, **kwargs):
        # Immutable — prevent updates
        if self.pk and FinancialLedger.objects.filter(pk=self.pk).exists():
            raise ValueError("Ledger entries are immutable. Use FinancialAdjustment for corrections.")
        if not self.reference_number:
            from django.utils import timezone
            suffix = str(self.pk).replace("-", "")[:12].upper()
            self.reference_number = f"CL-{timezone.now():%Y%m%d}-{suffix}"
        super().save(*args, **kwargs)


class ShareProduct(TenantScopedModel):
    """Versioned share issue terms; share capital is separate from savings."""
    class OwnershipModel(models.TextChoices):
        UNITARY = "unitary", "One unit per member"
        MULTI = "multi", "Multiple units per member"

    name = models.CharField(max_length=120)
    code = models.SlugField(max_length=50)
    description = models.TextField(blank=True, default="")
    price_per_unit = models.DecimalField(max_digits=12, decimal_places=2)
    ownership_model = models.CharField(max_length=12, choices=OwnershipModel.choices)
    min_units = models.PositiveIntegerField(default=1)
    max_units = models.PositiveIntegerField(null=True, blank=True)
    authorized_units = models.PositiveIntegerField(null=True, blank=True)
    issued_units = models.PositiveIntegerField(default=0)
    version = models.PositiveIntegerField(default=1)
    effective_from = models.DateField()
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = [("tenant", "code", "version")]
        ordering = ["code", "-version"]


class Shareholding(TenantScopedModel):
    """Member share register. Only issued and fully paid units qualify by default."""
    class Status(models.TextChoices):
        SUBSCRIBED = "subscribed", "Subscribed"
        PART_PAID = "part_paid", "Part paid"
        PAID = "paid", "Paid"
        CANCELLED = "cancelled", "Cancelled"

    product = models.ForeignKey(ShareProduct, on_delete=models.PROTECT, related_name="holdings")
    member_profile = models.ForeignKey("users.MemberProfile", on_delete=models.PROTECT, related_name="shareholdings")
    units = models.PositiveIntegerField()
    units_paid = models.PositiveIntegerField(default=0)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBSCRIBED)
    certificate_reference = models.CharField(max_length=100, blank=True, default="")
    issued_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class ShareTransaction(TenantScopedModel):
    """Append-only share capital events, separate from FinancialLedger savings balances."""
    class Event(models.TextChoices):
        SUBSCRIPTION = "subscription", "Subscription"
        PAYMENT = "payment", "Payment"
        ISSUE = "issue", "Issue"
        DIVIDEND = "dividend", "Dividend"
        REVERSAL = "reversal", "Reversal"

    holding = models.ForeignKey(Shareholding, on_delete=models.PROTECT, related_name="transactions")
    event = models.CharField(max_length=20, choices=Event.choices)
    units = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=120, blank=True, default="")
    actor = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT)
    note = models.TextField(blank=True, default="")


class DividendDeclaration(TenantScopedModel):
    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        APPROVED = "approved", "AGM approved"
        CANCELLED = "cancelled", "Cancelled"

    financial_year = models.CharField(max_length=20)
    record_date = models.DateField()
    per_share_amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    agm_reference = models.CharField(max_length=120, blank=True, default="")
    proposed_by = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT, related_name="proposed_dividends")
    approved_by = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT, null=True, blank=True, related_name="approved_dividends")
    approved_at = models.DateTimeField(null=True, blank=True)


class ShareholdingSnapshot(TenantScopedModel):
    declaration = models.ForeignKey(DividendDeclaration, on_delete=models.PROTECT, related_name="snapshots")
    member_profile = models.ForeignKey("users.MemberProfile", on_delete=models.PROTECT, related_name="shareholding_snapshots")
    product = models.ForeignKey(ShareProduct, on_delete=models.PROTECT, related_name="dividend_snapshots")
    paid_units = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    source_holding_ids = models.JSONField(default=list)

    class Meta:
        unique_together = [("declaration", "member_profile", "product")]


class DividendEntitlement(TenantScopedModel):
    class Status(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        PAYABLE = "payable", "Payable"
        PAID = "paid", "Paid"
        WITHHELD = "withheld", "Withheld"
        REINVESTED = "reinvested", "Reinvested"
        CANCELLED = "cancelled", "Cancelled"

    declaration = models.ForeignKey(DividendDeclaration, on_delete=models.PROTECT, related_name="entitlements")
    member_profile = models.ForeignKey("users.MemberProfile", on_delete=models.PROTECT, related_name="dividend_entitlements")
    eligible_units = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    payment_reference = models.CharField(max_length=120, blank=True, default="")
    recorded_by = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        unique_together = [("declaration", "member_profile")]


class MemberContributionAgreement(TenantScopedModel):
    """Approved member-specific compulsory contribution amount with effective dates."""
    member_profile = models.ForeignKey("users.MemberProfile", on_delete=models.PROTECT, related_name="contribution_agreements")
    plan = models.ForeignKey(ContributionPlan, on_delete=models.PROTECT, related_name="member_agreements")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    reason = models.TextField()
    policy_version = models.PositiveIntegerField(default=1)
    approved_by = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT, related_name="approved_contribution_agreements")


class ExitRequest(TenantScopedModel):
    """Member exit and compulsory-savings settlement workflow; no automatic offsets."""
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        IN_REVIEW = "in_review", "In review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        SETTLED = "settled", "Settled"

    member_profile = models.ForeignKey("users.MemberProfile", on_delete=models.PROTECT, related_name="exit_requests")
    requested_exit_date = models.DateField()
    reason = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    gross_contribution_balance = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    deductions = models.JSONField(default=list, blank=True)
    proposed_payable = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    decision_by = models.ForeignKey("users.UserAccount", on_delete=models.PROTECT, null=True, blank=True, related_name="exit_decisions")
    decision_reason = models.TextField(blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    policy_version = models.PositiveIntegerField(default=1)
    payment_reference = models.CharField(max_length=120, blank=True, default="")


class FinancialAdjustment(TenantScopedModel):
    """
    Controlled corrections to the financial ledger.
    Every adjustment creates a new ledger entry (never modifies existing ones).
    All adjustments require approval and are fully audited.
    """

    class AdjustmentType(models.TextChoices):
        CREDIT = "credit", "Credit (Add)"
        DEBIT = "debit", "Debit (Subtract)"

    member_profile = models.ForeignKey(
        "users.MemberProfile",
        on_delete=models.CASCADE,
        related_name="financial_adjustments",
    )
    adjustment_type = models.CharField(max_length=10, choices=AdjustmentType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.TextField(help_text="Explanation for the adjustment.")
    approved_by = models.ForeignKey(
        "users.UserAccount",
        on_delete=models.SET_NULL,
        null=True,
        related_name="approved_adjustments",
    )

    def __str__(self):
        return f"Adjustment: {self.member_profile.user.email} {self.adjustment_type} ₦{self.amount}"


class ContributionClaim(TenantScopedModel):
    """
    A member's self-reported contribution payment awaiting officer review.

    Members cannot mark their own entries confirmed — an officer always
    makes the final call. A claim links a member_profile + amount +
    optional payment reference to a specific ContributionEntry. Confirming
    a claim records the payment through the same path as a direct
    confirmation; rejecting leaves the entry untouched.
    """

    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    entry = models.ForeignKey(
        ContributionEntry,
        on_delete=models.CASCADE,
        related_name="claims",
    )
    member_profile = models.ForeignKey(
        "users.MemberProfile",
        on_delete=models.CASCADE,
        related_name="contribution_claims",
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text="Amount the member says they paid.",
    )
    reference = models.CharField(
        max_length=200, blank=True, default="",
        help_text="Payment reference — transfer slip, receipt or payroll code.",
    )
    receipt = models.FileField(
        upload_to="contribution-claims/%Y/%m/",
        null=True,
        blank=True,
        help_text="Optional payment receipt or transfer evidence (PDF, JPG or PNG).",
    )
    note = models.TextField(blank=True, default="", help_text="Optional message from the member.")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    reviewed_by = models.ForeignKey(
        "users.UserAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_contribution_claims",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "status"])]

    def __str__(self):
        return f"Claim: {self.member_profile.user.email} ₦{self.amount} ({self.status})"
