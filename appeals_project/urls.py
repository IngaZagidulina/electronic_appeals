from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView


urlpatterns = [
    path(
        "",
        RedirectView.as_view(
            url="/appeals/create/",
            permanent=False,
        ),
        name="home",
    ),
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(
        template_name="registration/login.html",
    ), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("appeals.urls")),
]


# Каталог MEDIA_ROOT (вложения обращений) НЕ раздаётся напрямую ни в
# режиме отладки, ни веб-сервером: файлы могут содержать персональные
# данные и выдаются только представлением attachment_download после
# проверки прав сотрудника.