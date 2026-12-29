"""An ARC request's state and due date on a page (``arc.shown``)."""

from django import template

from arc import shown

register = template.Library()
register.filter("arc_label", shown.label)
register.filter("arc_badge", shown.badge_state)
register.filter("arc_due", shown.decision_due)
