from django.urls import path

from analytics import views

urlpatterns = [
    path("board/site-use/", views.site_use, name="site_use"),
    path("board/site-use/export.csv", views.site_use_export, name="site_use_export"),
]
