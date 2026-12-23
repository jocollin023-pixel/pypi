from django.urls import path

from . import pypi_views as v

app_name = "pypi"

urlpatterns = [
    path("<slug:repo>/simple/", v.simple_index, name="simple_index"),
    path("<slug:repo>/simple/<str:name>/", v.simple_project, name="simple_project"),
    path("<slug:repo>/packages/<str:name>/<str:filename>", v.download, name="download"),
    path("<slug:repo>/legacy/", v.upload, name="upload"),
    path("<slug:repo>/", v.upload, name="upload_root"),
]
