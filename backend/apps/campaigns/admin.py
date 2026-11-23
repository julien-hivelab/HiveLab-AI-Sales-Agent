from django.contrib import admin

from apps.campaigns.models import Campaign


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = ("name", "segment", "enabled", "updated_at")
    list_filter = ("segment", "enabled")
    search_fields = ("name",)
    readonly_fields = ("created_at", "updated_at")
