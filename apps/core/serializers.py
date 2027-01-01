"""
Core app serializers for tenant management.
"""
from django.db import transaction
from rest_framework import serializers

from .models import Tenant, TenantBranding, TenantMemberImport, TenantRuleSet, TenantSettings


class TenantBrandingSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantBranding
        fields = ["logo_url", "primary_color", "secondary_color", "app_name_override"]


class TenantSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantSettings
        fields = [
            "currency",
            "timezone",
            "locale",
            "financial_year_start_month",
            "new_member_contribution_start",
            "notification_policy",
        ]


class TenantRuleSetSerializer(serializers.ModelSerializer):
    is_active = serializers.ReadOnlyField()

    class Meta:
        model = TenantRuleSet
        fields = [
            "id",
            "version",
            "active_from",
            "active_to",
            "rules",
            "notes",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "version", "created_at"]


class TenantListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for tenant listing."""

    class Meta:
        model = Tenant
        fields = [
            "id",
            "code",
            "name",
            "cooperative_type",
            "status",
            "onboarding_state",
            "institution_name",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]


PHONE_MAX_LENGTH_ERROR = {
    "max_length": "Phone number is too long — use international format like +234 801 234 5678."
}


class TenantDetailSerializer(serializers.ModelSerializer):
    """Full detail serializer for tenant management."""

    branding = TenantBrandingSerializer(read_only=True)
    settings = TenantSettingsSerializer(read_only=True)
    active_rule_set = serializers.SerializerMethodField()
    primary_contact_phone = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        error_messages=PHONE_MAX_LENGTH_ERROR,
    )

    class Meta:
        model = Tenant
        fields = [
            "id",
            "code",
            "name",
            "cooperative_type",
            "description",
            "status",
            "onboarding_state",
            "primary_contact_email",
            "primary_contact_phone",
            "institution_name",
            "address",
            "branding",
            "settings",
            "active_rule_set",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_active_rule_set(self, obj):
        active = obj.rule_sets.filter(active_to__isnull=True).first()
        if active:
            return TenantRuleSetSerializer(active).data
        return None


class TenantCreateSerializer(serializers.ModelSerializer):
    """
    Serializer for creating a new tenant (onboarding).

    Beyond the tenant row itself, creation provisions the society end-to-end:
    tenant-scoped roles, a default rule set, and — when `admin_email` is
    given — the first SOCIETY_ADMIN account with an invitation email.
    """

    admin_email = serializers.EmailField(required=False, allow_blank=True)
    admin_first_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    admin_last_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    seed_default_rules = serializers.BooleanField(default=True)
    primary_contact_phone = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        error_messages=PHONE_MAX_LENGTH_ERROR,
    )

    class Meta:
        model = Tenant
        fields = [
            "id",
            "code",
            "name",
            "cooperative_type",
            "description",
            "primary_contact_email",
            "primary_contact_phone",
            "institution_name",
            "address",
            "admin_email",
            "admin_first_name",
            "admin_last_name",
            "seed_default_rules",
        ]
        read_only_fields = ["id"]

    def to_representation(self, instance):
        data = TenantDetailSerializer(instance, context=self.context).data
        provisioning = getattr(self, "_provisioning", None)
        if provisioning:
            data["provisioning"] = provisioning
        return data

    @transaction.atomic
    def create(self, validated_data):
        from .services import provision_tenant

        admin_email = validated_data.pop("admin_email", "")
        admin_first_name = validated_data.pop("admin_first_name", "")
        admin_last_name = validated_data.pop("admin_last_name", "")
        seed_rules = validated_data.pop("seed_default_rules", True)

        tenant = super().create(validated_data)
        # Auto-create branding and settings with defaults
        TenantBranding.objects.create(tenant=tenant)
        TenantSettings.objects.create(tenant=tenant)

        admin = None
        if admin_email:
            admin = {
                "email": admin_email,
                "first_name": admin_first_name,
                "last_name": admin_last_name,
            }

        self._provisioning = provision_tenant(
            tenant,
            created_by=self.context["request"].user,
            request=self.context["request"],
            admin=admin,
            seed_rules=seed_rules,
        )
        return tenant


class TenantMemberImportSerializer(serializers.ModelSerializer):
    class Meta:
        model = TenantMemberImport
        fields = [
            "id",
            "source_file_url",
            "status",
            "total_rows",
            "successful_rows",
            "failed_rows",
            "error_log",
            "created_at",
        ]
        read_only_fields = ["id", "status", "total_rows", "successful_rows", "failed_rows", "error_log", "created_at"]
