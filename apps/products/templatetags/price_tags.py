from django import template
from decimal import Decimal, InvalidOperation

register = template.Library()

@register.filter
def money(amount, currency):
    if amount is None or amount == '':
        return '—'
    try:
        amount = Decimal(str(amount))
        if not amount.is_finite():
            return '—'
    except (InvalidOperation, ValueError):
        return '—'
    value = f'{amount:,.2f}'
    if currency == 'UNK' or not currency:
        return f'{value} (currency unknown)'
    return f'{currency} {value}'

@register.filter
def percent(value):
    try:
        return f'{max(0,min(100,float(value)*100)):.1f}'
    except (ValueError, TypeError):
        return '0.0'

@register.filter
def subtract(value, other):
    try:
        return Decimal(str(value)) - Decimal(str(other))
    except (ValueError, InvalidOperation):
        return None
