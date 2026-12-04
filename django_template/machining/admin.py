from django.contrib import admin

from .models import CuttingData, Machine, Manufacturer, Material, Tool


class CuttingDataInline(admin.TabularInline):
    model = CuttingData
    extra = 1


@admin.register(Tool)
class ToolAdmin(admin.ModelAdmin):
    list_display = ("catalog_number", "name", "manufacturer", "tool_type", "diameter", "flutes", "cutting_length", "coating")
    list_filter = ("tool_type", "manufacturer", "flutes")
    search_fields = ("catalog_number", "name")
    inlines = [CuttingDataInline]


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = ("name", "designation", "iso_group", "hardness_hb", "kc11", "mc", "vc_factor")
    list_filter = ("iso_group",)
    search_fields = ("name", "designation")


@admin.register(CuttingData)
class CuttingDataAdmin(admin.ModelAdmin):
    list_display = ("tool", "iso_group", "operation", "vc_min", "vc_max", "fz", "ap_max", "ae_max")
    list_filter = ("iso_group", "operation", "tool__manufacturer")


admin.site.register(Manufacturer)
admin.site.register(Machine)
