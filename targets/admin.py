from django.contrib import admin

from .models import SavingsTarget, TargetContribution


@admin.register(SavingsTarget)
class SavingsTargetAdmin(admin.ModelAdmin):
    list_display = ('id', 'member', 'name', 'target_amount', 'category', 'is_priority', 'is_draft', 'is_archived')
    list_filter = ('category', 'is_priority', 'is_draft', 'is_archived')
    search_fields = ('name', 'member__membership_id')


@admin.register(TargetContribution)
class TargetContributionAdmin(admin.ModelAdmin):
    list_display = ('id', 'target', 'amount', 'note', 'created_at')
    readonly_fields = ('created_at',)
