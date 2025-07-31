from typing import cast

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from django.utils import timezone

from adrf import viewsets as aviewsets
from rest_framework import decorators
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated

from indexer.authentication import APIKeyAuthentication
from indexer.models import Conversation, ConversationTurn, Project
from indexer.serializers import MinimalProjectSerializer, ProjectSerializer

from query.agent import QueryAgent


class AuthView(APIView):
    authentication_classes = [APIKeyAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, *args, **kwargs) -> Response:
        return Response(status=200)


class ProjectViewset(aviewsets.ModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
    authentication_classes = [APIKeyAuthentication]

    def get_serializer_class(self):
        if self.action == "list":
            return MinimalProjectSerializer

        return ProjectSerializer

    def get_queryset(self):
        signed_in_user = self.request.user
        user_visibilities = signed_in_user.project_visibilities.all()
        return Project.objects.filter(visibilities__in=user_visibilities)

    def get_object(self):
        lookup_value = self.kwargs.get(self.lookup_field)
        if lookup_value is None:
            raise Response({"error": "No lookup value provided."}, status=400)

        qs = self.get_queryset()
        # If the lookup value is all digits, assume it's an integer ID.
        if lookup_value.isdigit():
            # Use the primary key (ID) lookup.
            return get_object_or_404(qs, pk=int(lookup_value))
        else:
            # Otherwise, assume it's a slug (or other unique string field).
            return get_object_or_404(qs, git_origin_digest=lookup_value)

    async def create(self, request, *args, **kwargs):
        pass

    async def destroy(self, request, *args, **kwargs):
        pass

    @decorators.action(detail=True, methods=["post"])
    def start_new_conversation(self, request, *args, **kwargs):
        project = cast(Project, self.get_object())
        signed_in_user = self.request.user
        project_visibility = project.visibilities.get(user=signed_in_user)
        conversation = Conversation.objects.create(
            project_visibility=project_visibility
        )
        return Response({"conversation_id": conversation.id})

    @decorators.action(detail=True, methods=["post"])
    async def query(self, request, *args, **kwargs):
        project = cast(Project, self.get_object())
        signed_in_user = self.request.user
        project_visibility = project.visibilities.get(user=signed_in_user)
        conversation = Conversation.objects.filter(
            project_visibility=project_visibility
        )
        if conversation:
            conversation = conversation.latest("created_at")
        else:
            conversation = Conversation.objects.create(
                project_visibility=project_visibility
            )

        query = request.data.get("query")
        mode = request.data.get("mode", "simple")
        assert mode == "simple", "Only simple mode is supported for now"

        now = timezone.now()
        query_agent = QueryAgent(project.pk)
        answer = await query_agent.query(query, conversation.pk)
        recent_turns = cast(QuerySet[ConversationTurn], conversation.turns).filter(
            created_at__gte=now
        )
        recent_function_call_outputs = recent_turns.filter(
            turn_type=ConversationTurn.TurnType.FUNCTION_CALL_OUTPUT
        ).order_by("created_at")

        serialized_function_call_outputs = [
            turn.serialize() for turn in recent_function_call_outputs
        ]

        return Response(
            {
                "answer": answer,
                "function_call_outputs": serialized_function_call_outputs,
            }
        )
