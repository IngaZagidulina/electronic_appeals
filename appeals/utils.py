from __future__ import annotations

import hashlib
import logging
import threading
from datetime import date

from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.http import HttpRequest
from django.utils import timezone
from better_profanity import profanity


logger = logging.getLogger(__name__)


# ============================================================
# Profanity
# ============================================================

# Встроенный словарь better-profanity — английский. Для русскоязычных
# обращений дополняем его базовым набором русской ненормативной лексики
# (в основах слова, без учёта всех словоформ).
_RUSSIAN_CENSOR_WORDS = [
    "блять", "бля", "сука", "хуй", "хуя", "хуе", "хер",
    "пизда", "пизд", "ебать", "ебал", "ебан", "ёб",
    "мудак", "мудило", "долбоеб", "гандон", "залупа",
    "пидор", "пидорас", "шлюха", "уебан", "чмо",
]

profanity.load_censor_words()
profanity.add_censor_words(_RUSSIAN_CENSOR_WORDS)

# Организация может дополнить словарь своими словами без изменения
# кода: переменная окружения PROFANITY_EXTRA_WORDS (через запятую).
_extra_words = getattr(settings, "PROFANITY_EXTRA_WORDS", [])

if _extra_words:
    profanity.add_censor_words(_extra_words)


def check_profanity(text: str) -> bool:
    """
    Проверяет текст на наличие ненормативной лексики.

    Возвращает True, если нежелательная лексика обнаружена.

    Результат используется только как признак для сотрудника
    (Appeal.has_profanity): словарная проверка может ошибаться,
    поэтому решение об отклонении обращения принимает человек.
    """

    if not text:
        return False

    return profanity.contains_profanity(text)


# ============================================================
# Appeal number
# ============================================================

def generate_appeal_number() -> str:
    """
    Формирует уникальный номер обращения.

    Формат:

        YYYY-MM-DD-XXXXX
    """

    from .models import Appeal

    today = timezone.localdate()

    count = Appeal.objects.filter(
        created_at__date=today
    ).count() + 1

    number = (
        f"{today:%Y-%m-%d}-{count:05d}"
    )

    # Небольшая защита от совпадения номера.
    # Например, при удалении/параллельном создании объектов.
    while Appeal.objects.filter(number=number).exists():
        count += 1

        number = (
            f"{today:%Y-%m-%d}-{count:05d}"
        )

    return number


# ============================================================
# Hash
# ============================================================

def hash_text(text: str) -> str:
    """
    Возвращает SHA-256 хеш текста.
    """

    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()


# ============================================================
# Email
# ============================================================

def send_email_safe(
    subject: str,
    message: str,
    recipient: str,
    wait_seconds: float = 3.0,
) -> bool:
    """
    Отправляет email и не даёт ошибке или медлительности
    почтового сервера "подвесить" страницу.

    Почему страница вообще могла зависать: EMAIL_TIMEOUT
    (настройки) ограничивает КАЖДУЮ отдельную сетевую операцию
    (подключение, отправку EHLO, STARTTLS, авторизацию и т.д.),
    но не суммарное время всего разговора с сервером. Если
    сервер медленно отвечает на нескольких таких шагах подряд,
    время ожидания складывается — 10 секунд на каждый шаг легко
    превращаются в 30-40 секунд ощутимого "зависания", хотя
    формально ничего не виснет бесконечно.

    Поэтому сама отправка выполняется в отдельном потоке, а
    представление ждёт результат не дольше wait_seconds. Если
    почта успевает уйти быстро (обычный случай при рабочем
    SMTP/console backend) — возвращаем реальный результат.
    Если сервер медленный/недоступен — не блокируем запрос
    дальше wait_seconds: поток с отправкой продолжает работать
    в фоне (может ещё успеть отправить письмо), а этой функции
    остаётся вернуть False, потому что за отведённое время
    подтверждения об успехе не было.
    """

    if not recipient:
        return False

    result: dict[str, bool] = {"sent": False}

    def _send() -> None:
        try:
            send_mail(
                subject=subject,
                message=message,
                from_email=getattr(
                    settings,
                    "DEFAULT_FROM_EMAIL",
                    "webmaster@localhost",
                ),
                recipient_list=[recipient],
                fail_silently=False,
            )

            result["sent"] = True

        except Exception:
            logger.exception(
                "Ошибка отправки email на %s",
                recipient,
            )

    thread = threading.Thread(target=_send, daemon=True)
    thread.start()
    thread.join(timeout=wait_seconds)

    return result["sent"]


# ============================================================
# Deadline color
# ============================================================

def get_days_left_color(days: int) -> str:
    """
    Возвращает название цветового варианта Bootstrap (без префикса)
    для отображения оставшегося срока.

    Шаблоны используют его как `text-bg-{{ days_left_color }}`
    (например, `text-bg-danger`) — это единый Bootstrap-класс,
    который одновременно задаёт и фон, и контрастный цвет текста.
    Если бы здесь возвращалось "bg-danger", получился бы
    несуществующий класс "text-bg-bg-danger", из-за чего бейдж
    оставался бы без фона, а текст — нечитаемым.
    """

    if days < 0:
        return "danger"

    if days <= 7:
        return "warning"

    return "success"


# ============================================================
# Rate limit
# ============================================================

def get_client_ip(request: HttpRequest) -> str:
    """
    Возвращает IP-адрес клиента.

    Заголовок X-Forwarded-For учитывается только если организация
    явно включила TRUST_X_FORWARDED_FOR (приложение работает за
    обратным прокси) — иначе его может подделать сам клиент.
    """

    if getattr(settings, "TRUST_X_FORWARDED_FOR", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")

        if forwarded:
            return forwarded.split(",")[0].strip()

    return request.META.get("REMOTE_ADDR", "") or "unknown"


def is_rate_limited(request: HttpRequest, scope: str) -> bool:
    """
    Простое ограничение частоты запросов с одного IP-адреса.

    Возвращает True, если за последние APPEAL_RATE_WINDOW_SECONDS
    секунд с этого адреса уже было APPEAL_RATE_LIMIT запросов
    в рамках scope. Значение APPEAL_RATE_LIMIT = 0 отключает
    ограничение. Счётчик хранится в кэше Django.
    """

    limit = getattr(settings, "APPEAL_RATE_LIMIT", 5)
    window = getattr(settings, "APPEAL_RATE_WINDOW_SECONDS", 600)

    if limit <= 0:
        return False

    key = f"rate:{scope}:{get_client_ip(request)}"

    if cache.add(key, 1, timeout=window):
        return False

    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)
        return False

    return count > limit
