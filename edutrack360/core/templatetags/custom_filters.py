from django import template

register = template.Library()

@register.filter
def get_item(container, key):
    """Works with both dictionaries and lists (using index)"""
    try:
        if isinstance(container, dict):
            return container.get(key)
        elif isinstance(container, (list, tuple)) and isinstance(key, int):
            return container[key] if 0 <= key < len(container) else None
        return None
    except (TypeError, AttributeError, IndexError):
        return None

# templatetags/custom_filters.py

@register.filter
def replace(value, arg):
    old, new = arg.split(',')
    return value.replace(old, new)


@register.filter
def pluck(items, key):
    return [item.get(key) for item in items]