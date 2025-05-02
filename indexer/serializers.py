from adrf import serializers as aserializers
from rest_framework import serializers

from indexer.models import Project, Entity, Reference

class ReferenceSerializer(aserializers.ModelSerializer):
    class Meta:
        model = Reference
        fields = ['id', 'from_entity', 'to_entity', 'type', 'description']

class EntitySerializer(aserializers.ModelSerializer):
    
    references = serializers.SerializerMethodField()

    class Meta:
        model = Entity
        fields = ['id', 'name', 'type', 'level', 'description', 'references', 'child_entities']

    def get_references(self, instance: Entity):
        references = Reference.objects.filter(from_entity=instance)
        return ReferenceSerializer(references, many=True).data

class ProjectSerializer(aserializers.ModelSerializer):
    entities = EntitySerializer(many=True, read_only=True)
    class Meta:
        model = Project
        fields = ['id', 'name', 'entities']


class MinimalProjectSerializer(aserializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ['id', 'name']