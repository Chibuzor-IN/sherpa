from adrf import serializers as aserializers
from rest_framework import serializers

from indexer.models import Project, Entity, Reference


class ReferenceSerializer(aserializers.ModelSerializer):
    class Meta:
        model = Reference
        fields = ["id", "from_entity", "to_entity", "type", "description"]


class EntitySerializer(aserializers.ModelSerializer):
    references = serializers.SerializerMethodField()
    parent_entity = serializers.SerializerMethodField()
    # The prebuilt admin visualiser bundle still reads descriptionSummary, and
    # its source isn't in this repo, so keep sending it until it's rebuilt.
    description_summary = serializers.CharField(source="description", read_only=True)

    class Meta:
        model = Entity
        fields = [
            "id",
            "name",
            "type",
            "level",
            "description",
            "description_summary",
            "references",
            "child_entities",
            "parent_entity",
        ]

    def get_references(self, instance: Entity):
        references = Reference.objects.filter(from_entity=instance)
        return ReferenceSerializer(references, many=True).data

    def get_parent_entity(self, instance: Entity) -> int | None:
        parent_entity = instance.parent_entities.all().first()
        if parent_entity:
            return parent_entity.pk

        return None


class ProjectSerializer(aserializers.ModelSerializer):
    entities = EntitySerializer(many=True, read_only=True)

    class Meta:
        model = Project
        fields = ["id", "name", "entities"]


class MinimalProjectSerializer(aserializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "name"]
