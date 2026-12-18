from django.contrib import admin

from branches.models import BusinessBranch

from .models import Business, BusinessMembership, BusinessSettings, BusinessType


@admin.register(BusinessType)
class BusinessTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


class BusinessBranchInline(admin.TabularInline):
    model = BusinessBranch
    extra = 0


class BusinessSettingsInline(admin.StackedInline):
    model = BusinessSettings
    extra = 0
    max_num = 1


class BusinessMembershipInline(admin.TabularInline):
    model = BusinessMembership
    extra = 0


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = ("business_name", "business_code", "owner", "business_type", "is_active")
    list_filter = ("is_active", "business_type")
    search_fields = ("business_name", "business_code", "email")
    readonly_fields = ("created_at", "updated_at")
    inlines = [BusinessMembershipInline, BusinessBranchInline, BusinessSettingsInline]
