from django import template

register = template.Library()

COLORS = {
    'info': 'info',
    'good': 'success', 'Good': 'success',
    'warning': 'warning', 'Moderate': 'warning',
    'critical': 'danger', 'Poor': 'danger',
}


@register.filter
def status_color(value):
    """Bootstrap colour name for a status."""
    return COLORS.get(value, 'secondary')


@register.filter
def get_item(mapping, key):
    return mapping.get(key) if mapping else None
