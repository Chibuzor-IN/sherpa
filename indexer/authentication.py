import hashlib

from rest_framework import authentication
from rest_framework import exceptions

from indexer.models import UserAPIKey

class APIKeyAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        api_key_str = request.headers.get('Sherpa-Api-Key')
        if not api_key_str:
            return None

        try:
            key_hash = hashlib.sha256(api_key_str.encode()).hexdigest()
            api_key = UserAPIKey.objects.get(key_hash=key_hash)
            user = api_key.user
            return (user, None)
        except UserAPIKey.DoesNotExist:
            raise exceptions.AuthenticationFailed('No such user')
        