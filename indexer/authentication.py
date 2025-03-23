from django.contrib.auth import get_user_model

from rest_framework import authentication
from rest_framework import exceptions

from indexer.models import UserAPIKey

User = get_user_model()

class APIKeyAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        api_key_str = request.META.get('API_KEY')
        if not api_key_str:
            return None

        try:
            api_key = UserAPIKey.objects.get(key_hash=hash(api_key_str))
            user = api_key.user
            return (user, None)
        except UserAPIKey.DoesNotExist:
            raise exceptions.AuthenticationFailed('No such user')
        