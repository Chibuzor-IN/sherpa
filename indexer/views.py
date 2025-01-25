from rest_framework import viewsets

from indexer.models import Project
from indexer.serializers import ProjectSerializer

class ProjectViewset(viewsets.ModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    def list(self, request, *args, **kwargs):
        pass
    
    def create(self, request, *args, **kwargs):
        pass
    
    def destroy(self, request, *args, **kwargs):
        pass
    