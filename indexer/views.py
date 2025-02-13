from typing import cast

from adrf import viewsets as aviewsets
from rest_framework import decorators, viewsets
from rest_framework.response import Response

from indexer.models import Project
from indexer.serializers import MinimalProjectSerializer, ProjectSerializer

from query.engine import QueryEngine

class ProjectViewset(aviewsets.ModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    def get_serializer_class(self):
        if self.action == 'list':
            return MinimalProjectSerializer
        
        return ProjectSerializer

    async def create(self, request, *args, **kwargs):
        pass
    
    async def destroy(self, request, *args, **kwargs):
        pass
    
    @decorators.action(detail=True, methods=['post'])
    async def query(self, request, *args, **kwargs):
        project = cast(Project, self.get_object())
        query = request.data.get('query')

        qe = QueryEngine(project.id)
        answer = await qe.aquery(query)

        return Response({'answer': answer})
