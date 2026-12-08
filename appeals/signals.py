from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import UserProfile


@receiver(post_save, sender=User)
def create_user_profile(
    sender,
    instance: User,
    created: bool,
    **kwargs,
) -> None:
    """
    Автоматически создаёт профиль для нового пользователя.
    """

    if created:
        UserProfile.objects.create(user=instance)