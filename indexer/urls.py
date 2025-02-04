# from django.urls import path

from rest_framework import routers

from indexer.views import ProjectViewset

urlpatterns = []

# TODO: Consider making new app for product API
router = routers.SimpleRouter(trailing_slash=False)
router.register(r'projects', ProjectViewset, basename='projects')
urlpatterns += router.urls
