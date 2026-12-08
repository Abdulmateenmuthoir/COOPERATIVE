"""
Core app views — Platform Admin (SUPER_ADMIN) tenant management.
"""
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from common.permissions import IsPlatformAdmin, IsPlatformAdminOrSocietyAdmin

from .models import Tenant, TenantBranding, TenantRuleSet, TenantSettings
from .serializers import (
    TenantBrandingSerializer,
    TenantCreateSerializer,
    TenantDetailSerializer,
    TenantListSerializer,
    TenantRuleSetSerializer,
    TenantSettingsSerializer,
)


class TenantViewSet(viewsets.ModelViewSet):
    """
    Platform-level tenant management.

    Platform admins (SUPER_ADMIN) have full control: they may list, create,
    configure, suspend, activate and deactivate any society.

    Society admins (SOCIETY_ADMIN) may also read and configure *their own*
    society — branding, settings and versioned rules — but never another
    society, and never the platform-level lifecycle actions.

    list:    GET /api/v1/platform/tenants/
    create:  POST /api/v1/platform/tenants/
    retrieve: GET /api/v1/platform/tenants/{id}/
    update:  PUT/PATCH /api/v1/platform/tenants/{id}/
    """

    queryset = Tenant.objects.all()
    permission_classes = [IsPlatformAdmin]
    search_fields = ["name", "code", "institution_name"]
    ordering_fields = ["name", "code", "created_at"]

    # Actions a SOCIETY_ADMIN may perform on their own tenant.
    # These are *action names* (the method names), not URL paths.
    SOCIETY_ADMIN_ACTIONS = ["retrieve", "branding", "tenant_settings", "rules", "onboarding", "onboarding_snooze"]

    def get_permissions(self):
        if self.action in self.SOCIETY_ADMIN_ACTIONS:
            return [IsPlatformAdminOrSocietyAdmin()]
        return [IsPlatformAdmin()]

    def get_serializer_class(self):
        if self.action == "list":
            return TenantListSerializer
        if self.action == "create":
            return TenantCreateSerializer
        return TenantDetailSerializer

    def get_queryset(self):
        """
        Platform admins see every tenant. A society admin only ever sees the
        society they administer — the route lives under /platform/ but the
        data is still tenant-isolated.
        """
        qs = super().get_queryset()

        if not self.request.user.is_platform_user:
            from apps.users.models import Membership

            qs = qs.filter(
                users_membership_set__user=self.request.user,
                users_membership_set__status=Membership.Status.ACTIVE,
                users_membership_set__role__code="SOCIETY_ADMIN",
            ).distinct()

        return qs

    # NOTE: GET is allowed so the action resolves to `self.action ==
    # "branding"` for read requests too. A PUT/PATCH-only action leaves
    # `self.action` as None on a GET, which would drop society admins back
    # to the platform-admin permission check.
    @action(detail=True, methods=["get", "put", "patch"])
    def branding(self, request, pk=None):
        """
        Manage tenant branding.
        GET/PUT/PATCH /api/v1/platform/tenants/{id}/branding/
        """
        tenant = self.get_object()
        branding, _ = TenantBranding.objects.get_or_create(tenant=tenant)

        if request.method == "GET":
            return Response(TenantBrandingSerializer(branding).data)

        serializer = TenantBrandingSerializer(branding, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        self._audit(request, tenant, "tenant_branding_updated", "Tenant branding updated")
        return Response(serializer.data)

    # NOTE: the method is named `tenant_settings`, not `settings`, because
    # `APIView.settings` is the DRF settings object. A method called
    # `settings` shadows it and every request to this viewset fails with
    # "AttributeError: 'function' object has no attribute
    # 'FORMAT_SUFFIX_KWARG'". The URL path is pinned with `url_path`.
    @action(detail=True, methods=["get", "put", "patch"], url_path="settings")
    def tenant_settings(self, request, pk=None):
        """
        Manage tenant settings.
        GET/PUT/PATCH /api/v1/platform/tenants/{id}/settings/
        """
        tenant = self.get_object()
        settings_obj, _ = TenantSettings.objects.get_or_create(tenant=tenant)

        if request.method == "GET":
            serializer = TenantSettingsSerializer(settings_obj)
            return Response(serializer.data)

        serializer = TenantSettingsSerializer(settings_obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        self._audit(request, tenant, "tenant_settings_updated", "Tenant settings updated")
        return Response(serializer.data)

    @action(detail=True, methods=["get", "post", "patch"])
    def rules(self, request, pk=None):
        """
        Manage tenant rule sets.
        GET   /api/v1/platform/tenants/{id}/rules/ — List all rule sets
        POST  /api/v1/platform/tenants/{id}/rules/ — Create new rule version
        PATCH /api/v1/platform/tenants/{id}/rules/ — Edit the active rule set in place
        """
        tenant = self.get_object()

        if request.method == "GET":
            rule_sets = TenantRuleSet.objects.filter(tenant=tenant)
            serializer = TenantRuleSetSerializer(rule_sets, many=True)
            return Response(serializer.data)

        if request.method == "PATCH":
            # In-place edit of the currently active rule set — for small
            # corrections. POST remains the path for publishing a new
            # versioned snapshot.
            active = (
                TenantRuleSet.objects.filter(tenant=tenant, active_to__isnull=True)
                .order_by("-version")
                .first()
            )
            if active is None:
                return Response(
                    {"detail": "No active rule set to edit. POST to create version 1."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            serializer = TenantRuleSetSerializer(active, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            self._audit(
                request,
                tenant,
                "tenant_rules_updated",
                f"Rule version {active.version} edited in place",
            )
            return Response(serializer.data)

        # Create new version — auto-increment version number
        latest = TenantRuleSet.objects.filter(tenant=tenant).order_by("-version").first()
        new_version = (latest.version + 1) if latest else 1

        # Deactivate current active rule set
        if latest and latest.active_to is None:
            from django.utils import timezone
            latest.active_to = timezone.now().date()
            latest.save(update_fields=["active_to", "updated_at"])

        serializer = TenantRuleSetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(tenant=tenant, version=new_version, created_by=request.user)
        self._audit(
            request,
            tenant,
            "tenant_rules_published",
            f"Rule version {new_version} published",
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def onboarding(self, request, pk=None):
        """
        GET /api/v1/platform/tenants/{id}/onboarding/

        Setup checklist for a society — which onboarding steps are done.
        Society admins may call this for their own tenant.
        """
        tenant = self.get_object()

        from apps.contributions.models import (
            ContributionCycle,
            ContributionPlan,
            ShareProduct,
        )
        from apps.loans.models import LoanProduct
        from apps.users.models import Membership, MemberProfile, Role

        active_memberships = Membership.objects.filter(
            tenant=tenant, status=Membership.Status.ACTIVE
        )
        admin_role_ids = Role.objects.filter(
            tenant=tenant, code="SOCIETY_ADMIN"
        ).values_list("id", flat=True)
        officer_role_ids = Role.objects.filter(
            tenant=tenant, code__in=["EXECUTIVE", "COMMITTEE_MEMBER"]
        ).values_list("id", flat=True)

        # Payroll completeness — share of active non-admin members whose
        # profile carries a payroll number (deduction schedules key off it).
        member_memberships = active_memberships.exclude(role_id__in=admin_role_ids)
        member_count = member_memberships.count()
        profiles_with_payroll = MemberProfile.objects.filter(
            tenant=tenant,
            user__memberships__in=member_memberships,
        ).exclude(payroll_no="").count()
        payroll_detail = (
            f"{profiles_with_payroll}/{member_count} members have payroll numbers"
            if member_count
            else "No members yet"
        )

        steps = [
            {
                "key": "rules_configured",
                "label": "Business rules configured",
                "done": TenantRuleSet.objects.filter(tenant=tenant).exists(),
            },
            {
                "key": "executives_invited",
                "label": "Executive team invited",
                "done": active_memberships.filter(role_id__in=officer_role_ids).exists(),
            },
            {
                "key": "members_imported",
                "label": "Members invited",
                "done": member_memberships.exists(),
            },
            {
                "key": "contribution_plan",
                "label": "Savings plan created",
                "done": ContributionPlan.objects.filter(tenant=tenant).exists(),
            },
            {
                "key": "share_product",
                "label": "Share capital product created",
                "optional": True,
                "done": ShareProduct.objects.filter(tenant=tenant).exists(),
            },
            {
                "key": "loan_product",
                "label": "Loan product created",
                "optional": True,
                "done": LoanProduct.objects.filter(tenant=tenant).exists(),
            },
            {
                "key": "member_profiles_complete",
                "label": "Member payroll data",
                "optional": True,
                "done": member_count > 0 and profiles_with_payroll == member_count,
                "detail": payroll_detail,
            },
            {
                "key": "first_cycle",
                "label": "First contribution cycle opened",
                "done": ContributionCycle.objects.filter(tenant=tenant).exists(),
            },
        ]

        required = [s for s in steps if not s.get("optional")]
        completed = sum(1 for s in steps if s["done"])

        # The caller's own snooze state — platform admins and users with no
        # membership in this tenant simply get null.
        membership = Membership.objects.filter(tenant=tenant, user=request.user).first()
        snoozed_until = (
            membership.onboarding_snoozed_until.isoformat()
            if membership and membership.onboarding_snoozed_until
            else None
        )

        return Response(
            {
                "tenant": str(tenant.id),
                "onboarding_state": tenant.onboarding_state,
                "steps": steps,
                "completed": completed,
                "total": len(steps),
                "complete": all(s["done"] for s in required),
                "snoozed_until": snoozed_until,
            }
        )

    @action(detail=True, methods=["post"], url_path="onboarding/snooze")
    def onboarding_snooze(self, request, pk=None):
        """
        POST /api/v1/platform/tenants/{id}/onboarding/snooze/

        Snoozes the onboarding wizard for the calling admin for 3 days.
        """
        from django.utils import timezone
        from apps.users.models import Membership

        tenant = self.get_object()
        membership = Membership.objects.filter(
            tenant=tenant, user=request.user
        ).first()
        if membership is None:
            return Response(
                {"detail": "No membership in this society."},
                status=status.HTTP_404_NOT_FOUND,
            )

        membership.onboarding_snoozed_until = timezone.now() + timezone.timedelta(days=3)
        membership.save(update_fields=["onboarding_snoozed_until", "updated_at"])
        return Response({"snoozed_until": membership.onboarding_snoozed_until.isoformat()})

    def _audit(self, request, tenant, action_code, description):
        """Record a configuration change. Platform paths have no request.tenant."""
        from apps.auditing.services import create_audit_log

        create_audit_log(
            tenant=tenant,
            actor=request.user if request.user.is_authenticated else None,
            action_code=action_code,
            action_category="update",
            description=description,
            entity_type="Tenant",
            entity_id=str(tenant.id),
            request=request,
        )

    @action(detail=True, methods=["post"])
    def suspend(self, request, pk=None):
        """Suspend a tenant. POST /api/v1/platform/tenants/{id}/suspend/"""
        tenant = self.get_object()
        tenant.status = Tenant.Status.SUSPENDED
        tenant.save(update_fields=["status", "updated_at"])
        return Response({"detail": f"Tenant '{tenant.name}' has been suspended."})

    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        """Activate a tenant. POST /api/v1/platform/tenants/{id}/activate/"""
        tenant = self.get_object()
        tenant.status = Tenant.Status.ACTIVE
        tenant.save(update_fields=["status", "updated_at"])
        return Response({"detail": f"Tenant '{tenant.name}' has been activated."})

    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        """Deactivate a tenant. POST /api/v1/platform/tenants/{id}/deactivate/"""
        tenant = self.get_object()
        tenant.status = Tenant.Status.DEACTIVATED
        tenant.save(update_fields=["status", "updated_at"])
        return Response({"detail": f"Tenant '{tenant.name}' has been deactivated."})


class PlatformStatsView(viewsets.ViewSet):
    """
    Platform-wide statistics for SUPER_ADMIN dashboard.
    GET /api/v1/platform/stats/
    """

    permission_classes = [IsPlatformAdmin]

    def list(self, request):
        from apps.users.models import Membership, UserAccount

        stats = {
            "total_tenants": Tenant.objects.count(),
            "active_tenants": Tenant.objects.filter(status=Tenant.Status.ACTIVE).count(),
            "suspended_tenants": Tenant.objects.filter(status=Tenant.Status.SUSPENDED).count(),
            "total_users": UserAccount.objects.count(),
            "total_memberships": Membership.objects.filter(status="active").count(),
        }
        return Response(stats)
