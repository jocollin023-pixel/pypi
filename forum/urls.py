from django.urls import path

from . import views

app_name = "forum"

urlpatterns = [
    path("", views.index, name="index"),
    path("new/", views.new_topic, name="new_discussion"),
    path("c/<slug:slug>/", views.category, name="category"),
    path("c/<slug:slug>/new/", views.new_topic, name="new_topic"),
    path("t/<int:pk>/", views.topic, name="topic"),
    path("t/<int:pk>/moderate/", views.moderate, name="moderate"),
    path("post/<int:pk>/edit/", views.edit_post, name="edit_post"),
    path("preview/", views.preview, name="preview"),
]
