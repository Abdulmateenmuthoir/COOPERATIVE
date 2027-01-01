"""
Users app serializers — Auth, Member Management, and RBAC.
"""
from django.contrib.auth import authenticate
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)

from .models import (
    MemberProfile,
    Membership,
    Permission,
    Role,
    UserAccount,
    UserPermissionOverride,
)


# ─── Auth Serializers ──────────────────────────────────────────────────


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """
    Custom JWT token serializer that includes tenant_id in the token claims.
    Every login must pass a valid society code. Platform accounts must also
    explicitly select platform-admin mode; the society code validates an
    active cooperative context without restricting their platform-wide role.
    """

    tenant_code = serializers.CharField(required=True, allow_blank=False)
    platform_admin = serializers.BooleanField(required=False, default=False)

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        # Add custom claims
        token["email"] = user.email
        token["full_name"] = user.full_name
        token["is_platform_user"] = user.is_platform_user
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        if self.user.must_change_password:
            raise serializers.ValidationError({
                "detail": "Set a permanent password using the one-time link in your email before signing in."
            })
        tenant_code = (attrs.get("tenant_code") or "").strip().lower()
        platform_admin_mode = attrs.get("platform_admin", False)

        if self.user.is_platform_user and not platform_admin_mode:
            raise serializers.ValidationError({
                "platform_admin": "Select the platform administrator option to sign in with this account."
            })
        if platform_admin_mode and not self.user.is_platform_user:
            raise serializers.ValidationError({
                "platform_admin": "This account is not a platform administrator. Leave this option unchecked and sign in with your society code."
            })

        tenant = self._resolve_active_tenant(tenant_code)

        if not self.user.is_platform_user:
            membership = (
                Membership.objects.filter(
                    tenant=tenant, user=self.user, status=Membership.Status.ACTIVE
                )
                .select_related("role")
                .first()
            )
            if not membership:
                raise serializers.ValidationError({
                    "tenant_code": "You are not an active member of this cooperative society. Check the code or ask the society administrator to add your membership."
                })

            # Inject tenant_id into the tokens
            from rest_framework_simplejwt.tokens import RefreshToken

            refresh = RefreshToken.for_user(self.user)
            refresh["tenant_id"] = str(tenant.id)
            refresh["tenant_code"] = tenant.code
            refresh["role"] = membership.role.code
            refresh["email"] = self.user.email
            refresh["full_name"] = self.user.full_name
            refresh["is_platform_user"] = self.user.is_platform_user

            data["refresh"] = str(refresh)
            data["access"] = str(refresh.access_token)
            data["tenant"] = {
                "id": str(tenant.id),
                "code": tenant.code,
                "name": tenant.name,
                "cooperative_type": tenant.cooperative_type,
            }
            data["role"] = membership.role.code

        # Add user info to response
        data["user"] = {
            "id": str(self.user.id),
            "email": self.user.email,
            "full_name": self.user.full_name,
            "is_platform_user": self.user.is_platform_user,
        }

        return data

    def _resolve_active_tenant(self, tenant_code):
        """
        Validate the society code for both cooperative and platform sign-ins.
        """
        from apps.core.models import Tenant

        if not tenant_code:
            raise serializers.ValidationError(
                {
                    "tenant_code": "Society code is required. Enter the short code provided by your cooperative."
                }
            )

        try:
            tenant = Tenant.objects.get(
                code=tenant_code, status=Tenant.Status.ACTIVE
            )
        except Tenant.DoesNotExist:
            raise serializers.ValidationError(
                {"tenant_code": "Invalid or inactive cooperative society."}
            )

        return tenant


class CustomTokenRefreshSerializer(TokenRefreshSerializer):
    """
    Token refresh that fails cleanly when the token's user no longer exists.

    SimpleJWT's default serializer looks the user up to enforce the auth
    rule but lets DoesNotExist escape as an unhandled 500. After a database
    swap or account deletion, stale refresh tokens are expected — they must
    get a 401 so clients drop the session and re-authenticate.
    """

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except ObjectDoesNotExist:
            raise AuthenticationFailed("User no longer exists.")


class PasswordChangeSerializer(serializers.Serializer):
    """Serializer for password change."""

    old_password = serializers.CharField(required=True)
    new_password = serializers.CharField(required=True, min_length=8)
    new_password_confirm = serializers.CharField(required=True)

    def validate_old_password(self, value):
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, data):
        if data["new_password"] != data["new_password_confirm"]:
            raise serializers.ValidationError({"new_password_confirm": "New passwords do not match."})
        return data


# ─── User & Member Serializers ─────────────────────────────────────────


class UserAccountSerializer(serializers.ModelSerializer):
    """Read-only user representation."""

    full_name = serializers.ReadOnlyField()

    class Meta:
        model = UserAccount
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "full_name",
            "phone",
            "status",
            "is_platform_user",
            "date_joined",
            "last_login",
        ]
        read_only_fields = ["id", "date_joined", "last_login"]


class MemberProfileSerializer(serializers.ModelSerializer):
    """Member profile with tenant-specific institutional data."""

    next_of_kin_phone = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        error_messages={
            "max_length": "Phone number is too long — use international format like +234 801 234 5678."
        },
    )

    class Meta:
        model = MemberProfile
        fields = [
            "id",
            "member_no",
            "employee_no",
            "payroll_no",
            "department",
            "faculty",
            "designation",
            "employment_status",
            "date_of_birth",
            "next_of_kin_name",
            "next_of_kin_phone",
            "bank_name",
            "bank_account_no",
            "joined_at",
            "contribution_start_date",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "contribution_start_date", "created_at", "updated_at"]


class MemberDetailSerializer(serializers.ModelSerializer):
    """Combined user + member profile for detailed member views."""

    user = UserAccountSerializer(read_only=True)
    profile = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    membership_status = serializers.SerializerMethodField()

    class Meta:
        model = Membership
        fields = [
            "id",
            "user",
            "profile",
            "role",
            "membership_status",
            "approved_by",
            "approved_at",
            "created_at",
        ]

    def get_profile(self, obj):
        profile = MemberProfile.objects.filter(tenant=obj.tenant, user=obj.user).first()
        if profile:
            return MemberProfileSerializer(profile).data
        return None

    def get_role(self, obj):
        return {"code": obj.role.code, "name": obj.role.name}

    def get_membership_status(self, obj):
        return obj.status


class MemberUpdateSerializer(serializers.Serializer):
    """Admin update for a member's shared identity and tenant profile."""

    first_name = serializers.CharField(max_length=100, required=False)
    last_name = serializers.CharField(max_length=100, required=False)
    email = serializers.EmailField(required=False)
    phone = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        error_messages={
            "max_length": "Phone number is too long — use international format like +234 801 234 5678."
        },
    )
    profile = MemberProfileSerializer(required=False)

    def validate_email(self, value):
        membership = self.instance
        if UserAccount.objects.filter(email__iexact=value).exclude(pk=membership.user_id).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return UserAccount.objects.normalize_email(value)

    def update(self, instance, validated_data):
        from django.db import transaction

        profile_data = validated_data.pop("profile", None)
        user_data = validated_data
        with transaction.atomic():
            for field, value in user_data.items():
                setattr(instance.user, field, value)
            if user_data:
                instance.user.save(update_fields=[*user_data.keys()])

            if profile_data is not None:
                profile, _ = MemberProfile.objects.get_or_create(
                    tenant=instance.tenant,
                    user=instance.user,
                )
                for field, value in profile_data.items():
                    setattr(profile, field, value)
                if profile_data:
                    profile.save(update_fields=[*profile_data.keys(), "updated_at"])
        return instance

    def to_representation(self, instance):
        return MemberDetailSerializer(instance, context=self.context).data


class MemberDirectorySerializer(serializers.ModelSerializer):
    """
    The society's member directory, without the institutional profile.

    A plain member may see who is in their society — that is what the
    guarantor picker needs — but the member profile carries employee and
    payroll numbers, a date of birth, next-of-kin details and bank
    coordinates, and none of that is any other member's business. So the
    directory carries names, email and role only.
    """

    user = UserAccountSerializer(read_only=True)
    role = serializers.SerializerMethodField()
    membership_status = serializers.SerializerMethodField()

    class Meta:
        model = Membership
        fields = [
            "id",
            "user",
            "role",
            "membership_status",
            "created_at",
        ]

    def get_role(self, obj):
        return {"code": obj.role.code, "name": obj.role.name}

    def get_membership_status(self, obj):
        return obj.status


class GuarantorCandidateSerializer(serializers.ModelSerializer):
    """
    A member who can be named as a guarantor.

    Deliberately narrow: the picker needs a display name, an email to
    disambiguate two people, and the profile id the API expects. It does not
    need, and must not receive, the member's employee number, payroll
    number or any other institutional detail.
    """

    full_name = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    profile_id = serializers.SerializerMethodField()

    class Meta:
        model = Membership
        fields = ["id", "full_name", "email", "profile_id"]

    def get_full_name(self, obj):
        return obj.user.full_name

    def get_email(self, obj):
        return obj.user.email

    def get_profile_id(self, obj):
        profile = MemberProfile.objects.filter(tenant=obj.tenant, user=obj.user).first()
        return str(profile.id) if profile else None


class MemberCreateSerializer(serializers.Serializer):
    """Serializer for creating a new member (admin-initiated)."""

    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=100)
    last_name = serializers.CharField(max_length=100)
    phone = serializers.CharField(
        max_length=32,
        required=False,
        allow_blank=True,
        default="",
        error_messages={
            "max_length": "Phone number is too long — use international format like +234 801 234 5678."
        },
    )
    role_code = serializers.CharField(max_length=50, required=False, allow_blank=True, default="MEMBER")
    member_no = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    employee_no = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    payroll_no = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    department = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    faculty = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    designation = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    contribution_start_mode = serializers.ChoiceField(
        choices=[("society_default", "Use society default"), ("joining_month", "Month the member joins"), ("next_month", "Month after the member joins")],
        required=False,
        default="society_default",
    )

    def validate_email(self, value):
        # Check if user already has membership in this tenant
        tenant = self.context["request"].tenant
        existing = Membership.objects.filter(
            tenant=tenant, user__email=value
        ).exists()
        if existing:
            raise serializers.ValidationError("A member with this email already exists in this cooperative.")
        return value

    def validate_role_code(self, value):
        # Blank means "use the default member role" — clients that send every
        # form field (including untouched optional ones) hit this path.
        if not value:
            return "MEMBER"
        # Tenant-scoped roles only: a society admin must never be able to hand
        # out a platform role (SUPER_ADMIN) by posting role_code directly.
        if not Role.objects.filter(code=value, scope=Role.Scope.TENANT).exists():
            raise serializers.ValidationError(f"Tenant role '{value}' does not exist.")
        return value

    def to_representation(self, instance):
        # `create()` returns a Membership, not the input payload, so DRF's
        # default representation (which reads email/first_name off it) would
        # raise AttributeError. Render the created membership instead.
        return MemberDetailSerializer(instance, context=self.context).data

    def create(self, validated_data):
        from .services import invite_member

        membership = invite_member(
            tenant=self.context["request"].tenant,
            data=validated_data,
            request=self.context["request"],
            approved_by=self.context["request"].user,
        )

        # First member invite moves the society into the importing stage.
        from apps.core.onboarding import advance_onboarding

        advance_onboarding(
            self.context["request"].tenant,
            self.context["request"].tenant.OnboardingState.IMPORTING,
        )
        return membership


# ─── RBAC Serializers ──────────────────────────────────────────────────


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ["id", "code", "module", "description"]


class RoleSerializer(serializers.ModelSerializer):
    permissions = PermissionSerializer(many=True, read_only=True)

    class Meta:
        model = Role
        fields = ["id", "code", "name", "scope", "description", "permissions"]


class MembershipStatusUpdateSerializer(serializers.Serializer):
    """
    Serializer for approving/suspending/removing members.

    `reason` is optional, but the UI asks for one whenever the change is
    not an approval, and it is recorded in the audit trail.
    """

    status = serializers.ChoiceField(choices=Membership.Status.choices)
    reason = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )

    def update(self, instance, validated_data):
        instance.status = validated_data["status"]
        if validated_data["status"] == Membership.Status.ACTIVE:
            instance.approved_by = self.context["request"].user
            instance.approved_at = timezone.now()
        instance.save()
        return instance


class MemberRoleUpdateSerializer(serializers.Serializer):
    """Serializer for changing a member's role."""

    role_code = serializers.CharField(max_length=50)

    def validate_role_code(self, value):
        tenant = getattr(self.context.get("request"), "tenant", None)
        if not tenant or not Role.objects.filter(
            code=value,
            scope=Role.Scope.TENANT,
            tenant=tenant,
        ).exists():
            raise serializers.ValidationError(f"Tenant role '{value}' does not exist.")
        return value


class UserPermissionOverrideSerializer(serializers.ModelSerializer):
    permission_code = serializers.CharField(source="permission.code", read_only=True)

    class Meta:
        model = UserPermissionOverride
        fields = [
            "id",
            "user",
            "permission",
            "permission_code",
            "effect",
            "reason",
            "granted_by",
            "created_at",
        ]
        read_only_fields = ["id", "granted_by", "created_at"]
