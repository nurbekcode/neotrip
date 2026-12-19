"""Enforce form quotas after CSRF validation and before view side effects."""
import logging
import os
from pathlib import Path
import sqlite3

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import translation

from .form_limits import (
    DEFAULT_TRUSTED_PROXIES,
    FORM_SCOPES,
    identities_for,
    reserve_submission,
)

logger = logging.getLogger(__name__)

MESSAGES = {
    "fr": (
        "Limite de demandes atteinte",
        "Vous pouvez envoyer ce formulaire 3 fois par période de 24 heures. "
        "Veuillez réessayer plus tard.",
        "Retour au formulaire",
        "Le service est temporairement indisponible. Veuillez réessayer.",
    ),
    "en": (
        "Submission limit reached",
        "You can submit this form 3 times in a 24-hour period. "
        "Please try again later.",
        "Return to form",
        "The service is temporarily unavailable. Please try again.",
    ),
    "ru": (
        "Лимит отправок достигнут",
        "Эту форму можно отправить не более 3 раз за 24 часа. "
        "Пожалуйста, повторите попытку позже.",
        "Вернуться к форме",
        "Сервис временно недоступен. Попробуйте ещё раз.",
    ),
}


class FormRateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method != "POST" or not request.resolver_match:
            return None
        scope = FORM_SCOPES.get(request.resolver_match.url_name)
        if not scope:
            return None

        user = getattr(request, "user", None)
        user_id = user.pk if user is not None and user.is_authenticated else None
        identities = identities_for(
            request.META,
            user_id=user_id,
            trusted_proxies=os.getenv(
                "FORM_RATE_LIMIT_TRUSTED_PROXIES", DEFAULT_TRUSTED_PROXIES
            ),
        )
        database = Path(settings.BASE_DIR) / "form_rate_limits.sqlite3"
        try:
            wait = reserve_submission(database, scope, identities)
        except (OSError, sqlite3.Error):
            # Do not silently bypass the quota when its storage is unavailable.
            logger.exception("Form rate limiter unavailable for %s", scope)
            return self._response(request, 503, 60)
        if wait:
            return self._response(request, 429, wait)
        return None

    @staticmethod
    def _response(request, status, wait):
        lang = (translation.get_language() or "fr").split("-")[0]
        title, message, back_label, unavailable = MESSAGES.get(lang, MESSAGES["en"])
        if status == 503:
            title = unavailable
            message = unavailable
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            response = HttpResponse(message, status=status, content_type="text/plain; charset=utf-8")
        else:
            response = render(
                request,
                "form_rate_limit.html",
                {"title": title, "message": message, "back_label": back_label,
                 "form_url": request.path, "language": lang},
                status=status,
            )
        response["Retry-After"] = str(wait)
        response["Cache-Control"] = "no-store"
        return response
