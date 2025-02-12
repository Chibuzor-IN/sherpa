from rest_framework import viewsets

from indexer.models import Project
from indexer.serializers import MinimalProjectSerializer, ProjectSerializer

class ProjectViewset(viewsets.ModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    def get_serializer_class(self):
        if self.action == 'list':
            return MinimalProjectSerializer
        
        return ProjectSerializer

    def create(self, request, *args, **kwargs):
        pass
    
    def destroy(self, request, *args, **kwargs):
        pass
    