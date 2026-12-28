from rest_framework import permissions


class IsOwnerOrAdmin(permissions.BasePermission):
    """Allow access to the object's owner or a staff/admin user."""

    def has_object_permission(self, request, view, obj) -> bool:
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_staff:
            return True
        return getattr(obj, 'user_id', None) == request.user.id


class IsAdminApprover(permissions.BasePermission):
    """Allow only authenticated staff/admin users to approve or reject requirements."""

    message = 'Only admin/staff users can approve or reject requirements.'

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_staff
        )
