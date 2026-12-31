from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.models import Permission
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import Role, User


class IsSuperuser(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user.is_authenticated and request.user.is_superuser)


class RoleSerializer(serializers.ModelSerializer):
    code = serializers.RegexField(r'^[a-z][a-z0-9_]{0,31}$', max_length=32)
    permissions = serializers.PrimaryKeyRelatedField(
        queryset=Permission.objects.all(), many=True, required=False
    )

    class Meta:
        model = Role
        fields = ('id', 'code', 'name', 'is_active', 'permissions')

    def validate_code(self, value):
        if self.instance and value != self.instance.code:
            raise serializers.ValidationError('The role code cannot be changed after creation.')
        if not self.instance and Role.objects.filter(code__iexact=value).exists():
            raise serializers.ValidationError('This role code already exists.')
        return value

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Enter a role name.')
        others = Role.objects.filter(name__iexact=value)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError('A role with this name already exists.')
        return value

    def validate_is_active(self, value):
        if not value and self.instance and self.instance.users.filter(is_active=True).exists():
            raise serializers.ValidationError('Reassign active users before deactivating this role.')
        return value


class ManagedUserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, trim_whitespace=False)
    assigned_role = serializers.PrimaryKeyRelatedField(queryset=Role.objects.filter(is_active=True))
    role_name = serializers.CharField(source='assigned_role.name', read_only=True)

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'department', 'assigned_role', 'role_name', 'is_active', 'password')

    def validate(self, attrs):
        password = attrs.get('password')
        if not self.instance and not password:
            raise serializers.ValidationError({'password': 'Enter an initial password.'})
        if password:
            validate_password(password, self.instance or User(username=attrs.get('username', ''), email=attrs.get('email', '')))
        if self.instance == self.context['request'].user and attrs.get('is_active') is False:
            raise serializers.ValidationError({'is_active': 'You cannot deactivate your own signed-in account.'})
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        instance = super().update(instance, validated_data)
        if password:
            instance.set_password(password)
            instance.save(update_fields=['password'])
        return instance


class RoleViewSet(viewsets.ModelViewSet):
    queryset = Role.objects.prefetch_related('permissions').all()
    serializer_class = RoleSerializer
    permission_classes = [IsSuperuser]
    http_method_names = ['get', 'post', 'patch', 'head', 'options']

    @action(detail=False, methods=['get'], url_path='available-permissions')
    def available_permissions(self, request):
        rows = Permission.objects.select_related('content_type').order_by(
            'content_type__app_label', 'content_type__model', 'codename'
        )
        return Response([{
            'id': row.pk, 'name': row.name,
            'app': row.content_type.app_label, 'model': row.content_type.model,
            'code': row.codename,
        } for row in rows])


class ManagedUserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.select_related('assigned_role').order_by('username')
    serializer_class = ManagedUserSerializer
    permission_classes = [IsSuperuser]
    http_method_names = ['get', 'post', 'patch', 'head', 'options']
