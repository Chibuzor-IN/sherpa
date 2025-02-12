from rest_framework import serializers

from indexer.models import Project, Entity, Reference

class ReferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Reference
        fields = ['id', 'from_entity', 'to_entity', 'type', 'description']

class EntitySerializer(serializers.ModelSerializer):
    
    references = serializers.SerializerMethodField()

    class Meta:
        model = Entity
        fields = ['id', 'name', 'type', 'level', 'description', 'references']

    def get_references(self, instance: Entity):
        references = Reference.objects.filter(from_entity=instance)
        return ReferenceSerializer(references, many=True).data

class ProjectSerializer(serializers.ModelSerializer):
    entities = EntitySerializer(many=True, read_only=True)
    class Meta:
        model = Project
        fields = ['id', 'name', 'entities']


class MinimalProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ['id', 'name']