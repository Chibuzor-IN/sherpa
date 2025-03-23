from typing import cast

from django.shortcuts import get_object_or_404

from adrf import viewsets as aviewsets
from rest_framework import decorators
from rest_framework.response import Response

from indexer.authentication import APIKeyAuthentication
from indexer.models import Project
from indexer.serializers import MinimalProjectSerializer, ProjectSerializer

from query.engine import QueryEngine

class ProjectViewset(aviewsets.ModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
    authentication_classes = [APIKeyAuthentication]

    def get_serializer_class(self):
        if self.action == 'list':
            return MinimalProjectSerializer
        
        return ProjectSerializer
    
    def get_queryset(self):
        signed_in_user = self.request.user
        user_visibilities = signed_in_user.project_visibilities.all()
        return Project.objects.filter(visibilities__in=user_visibilities)

    def get_object(self):
        lookup_value = self.kwargs.get(self.lookup_field)
        if lookup_value is None:
            raise Response({'error': 'No lookup value provided.'}, status=400)

        # If the lookup value is all digits, assume it's an integer ID.
        if lookup_value.isdigit():
            # Use the primary key (ID) lookup.
            return get_object_or_404(Project, pk=int(lookup_value))
        else:
            # Otherwise, assume it's a slug (or other unique string field).
            return get_object_or_404(Project, git_origin=lookup_value)
        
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
