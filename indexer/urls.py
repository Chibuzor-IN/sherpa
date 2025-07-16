from django.urls import path

from rest_framework import routers

from indexer.views import AuthView, ProjectViewset

urlpatterns = []

# TODO: Consider making new app for product API
router = routers.SimpleRouter(trailing_slash=False)
router.register(r"projects", ProjectViewset, basename="projects")
urlpatterns += router.urls

urlpatterns += [
    path("validate-key/", AuthView.as_view(), name="auth"),
]
