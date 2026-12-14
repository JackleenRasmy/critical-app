from django import template

from ..services import charts, evidence

register = template.Library()


@register.filter
def num(value):
    """Compact number: 72.0 -> 72, 72.5 -> 72.5, None -> en dash."""
    if value is None or value == "":
        return "–"
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return value


@register.filter
def pct(value):
    return "–" if value is None else f"{round(float(value) * 100)}%"


@register.filter
def score_colour(value):
    return charts.colour_for(value)


@register.filter
def answer_class(value):
    return {"Yes": "yes", "No": "no", "Can't Tell": "cant", "Not Applicable": "na", "Narrative": "narr"}.get(value, "none")


@register.filter
def verification_label(value):
    return evidence.STATUS_LABELS.get(value, "Not verified")


@register.filter
def get(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def dash(value):
    """Stroke-dasharray length for a 0-100 score on a circle of circumference 100."""
    return 0 if value is None else max(0, min(100, float(value)))


@register.inclusion_tag("appraisal/_evidence.html")
def evidence_list(items, appraisal_id, empty=""):
    return {"items": items or [], "appraisal_id": appraisal_id, "empty": empty}
