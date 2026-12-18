from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import ShopkeeperAccountAction, ShopkeeperApplication, User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    ordering = ("email",)
    list_display = (
        "email",
        "phone_number",
        "first_name",
        "account_status",
        "is_staff",
        "is_active",
    )
    search_fields = ("email", "phone_number", "first_name", "last_name")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "phone_number")}),
        ("Shopkeeper approval", {"fields": ("account_status",)}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important dates", {"fields": ("last_login", "created_at", "updated_at")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "password1", "password2")}),
    )
    readonly_fields = ("account_status", "created_at", "updated_at", "last_login")


@admin.register(ShopkeeperApplication)
class ShopkeeperApplicationAdmin(admin.ModelAdmin):
    list_display = ("user", "status", "submitted_at", "reviewed_at", "reviewed_by")
    list_filter = ("status",)
    search_fields = ("user__phone_number", "user__first_name", "user__last_name")
    readonly_fields = (
        "user",
        "status",
        "submitted_at",
        "reviewed_at",
        "reviewed_by",
        "rejection_reason",
        "admin_remarks",
        "updated_at",
    )


@admin.register(ShopkeeperAccountAction)
class ShopkeeperAccountActionAdmin(admin.ModelAdmin):
    list_display = ("user", "action", "actor", "created_at")
    list_filter = ("action",)
    search_fields = ("user__phone_number", "user__first_name", "actor__email")
    readonly_fields = ("user", "actor", "action", "reason", "created_at")
