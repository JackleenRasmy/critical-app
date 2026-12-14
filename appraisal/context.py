from .services import llm, scoring


def app_context(request):
    return {
        "app_name": "AI Critical Appraisal Assistant",
        "reviewer_name": reviewer_name(request),
        "llm_problem": llm.setup_problem() if getattr(request, "user", None) and request.user.is_authenticated else "",
        "score_disclaimer": scoring.DISCLAIMER,
    }


def reviewer_name(request) -> str:
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return user.get_full_name() or user.get_username()
    return ""
