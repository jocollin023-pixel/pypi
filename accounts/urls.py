from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("register/", views.register, name="register"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("profile/", views.profile, name="profile"),
    path("security/", views.security, name="security"),
    path("packages/", views.my_packages, name="my_packages"),
    path("u/<str:username>/", views.public_profile, name="public_profile"),
    path("u/<str:username>/avatar/", views.avatar, name="avatar"),
]
