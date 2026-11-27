from rest_framework.generics import RetrieveAPIView
from rest_framework.serializers import ModelSerializer, SerializerMethodField
from rest_framework.throttling import AnonRateThrottle
from .models import User


class UserSerializer(ModelSerializer):
    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'name', 'role', 'department')

    name = SerializerMethodField()
    role = SerializerMethodField()

    def get_role(self, user):
        return user.effective_role

    def get_name(self, user):
        return user.get_full_name() or user.username


from .integrated_auth import ERPLoginView as LoginView


class MeView(RetrieveAPIView):
    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user
