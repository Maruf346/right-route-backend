from django.contrib.auth import logout
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.request import Request
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework import status
from rest_framework_simplejwt.views import TokenRefreshView, TokenVerifyView
from account.models import User, OTPVerification, UserLogDevice, TeamMemberInvite, TeamMember
from rest_framework.exceptions import ValidationError, NotFound, PermissionDenied
from rest_framework_simplejwt.exceptions import TokenError, InvalidToken
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes
from .serializers import (
    ContinueSerializer,
    LoginSerializer,
    CreatePasswordSerializer,
    VerifyOTPSerializer,
    ChangePasswordSerializer,
    ResendOTPSerializer,
    ChangeEmailSerializer,
    ResetPasswordSerializer,
    ForgetPasswordSerializer,
    
    CurrentUserSerializer, DeviceInfoSerializer
)
from .utils import OwnAPIView
from django.db import transaction
from core.constants import OTPPurpose, TeamMemberInviteStatus
import random
from .emailsend import EmailOTPSend
from django.contrib.auth.hashers import identify_hasher
from django.utils import timezone


@extend_schema(
    tags=["Auth - Account"],
    summary="Device Info",
    description="Device Info",
)
class DeviceInfoView(APIView):
    permission_classes = [IsAuthenticatedOrReadOnly]
    
    def get_device(self, device_id):
        try:
            return get_object_or_404(UserLogDevice, device_id=device_id)
        except:
            return None

    def get(self, request, *args, **kwargs):
        serializer = DeviceInfoSerializer(data=request.data)
        device_name = request.headers.get("User-Agent")
        serializer.is_valid(raise_exception=True)
        
        device_info = self.get_device(device_id=serializer.validated_data["device_id"])
        if device_info is None:
            return Response(
                {
                    "success": True,
                    "device_register": False,
                    "device_secure": False
                }, status=status.HTTP_200_OK
            )
        else:
            if device_info.device_name != device_name:
                return Response(
                    {
                        "success": True,
                        "device_register": True,
                        "device_secure": False,
                        "device_user_email": device_info.user.email
                    }, status=status.HTTP_200_OK
                )
            else:
                return Response(
                    {
                        "success": True,
                        "device_register": True,
                        "device_secure": True,
                        "device_user_email": device_info.user.email
                    }, status=status.HTTP_200_OK
                )

    def post(self, request):
        try:
            device_name = request.headers.get("User-Agent")
            print("device_name: ", device_name)
            serializer = DeviceInfoSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            device, created = UserLogDevice.objects.update_or_create(
                user=request.user,
                device_id=serializer.validated_data["device_id"],
                defaults={
                    "device_name": device_name,
                }
            )
            return Response({
                "success": True,
                "message": (
                    "Device registered"
                    if created
                    else "Device updated"
                )
            })
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {
                    "success": False,
                    "detail": error
                }, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {
                    "success": False,
                    "detail": str(e)
                }, status=status.HTTP_400_BAD_REQUEST
            )


@extend_schema(
    tags=["Auth - Account"],
    summary="Continue",
    description="Continue",
)
class ContinueAPIView(OwnAPIView):
    serializer_class = ContinueSerializer
    authentication_classes = []
    permission_classes = []

    def generate_otp(self):
        return str(random.randint(100000, 999999))

    def send_otp(self, email: str, purpose: OTPPurpose, user=None) -> OTPVerification:
        OTPVerification.objects.filter(email=email, purpose=OTPPurpose.LOGIN).delete()
        otp_object = OTPVerification.objects.create(
            user=user, email=email, purpose=purpose, otp_code=self.generate_otp()
        )
        
        EmailOTPSend(otp_object)
        return otp_object

    def user_has_valid_password(self, email):
        try:
            user = User.objects.get(email=email)
            identify_hasher(user.password)
            return True
        except:
            return False
    
    def success_response(self, serializer):
        email = serializer.validated_data["email"]
        register_user_exists = self.user_has_valid_password(email)

        if not register_user_exists:
            next_step = "CREATE_PASSWORD"
        else:
            user = User.objects.get(email=email)
            if user.is_email_verified:
                # Email was already verified by OTP at registration, so login is
                # email + password only (also lets App Store / Play reviewers sign in).
                next_step = "SUBMIT_PASSWORD"
            else:
                # Account exists but its email was never verified: verify it first.
                self.send_otp(email=email, purpose=OTPPurpose.LOGIN, user=user)
                next_step = "OTP_VERIFY"

        return Response(
            {
                "success": True,
                "email": email,
                "is_registered": register_user_exists,
                "next_step": next_step,
            }
        )

@extend_schema(
    tags=["Auth - Account"],
    summary="Create Password",
    description="Create Password",
)
class CreatePasswordAPIView(OwnAPIView):
    serializer_class = CreatePasswordSerializer
    authentication_classes = []
    permission_classes = []

    def success_response(self, serializer):
        serializer.create_user()
        return Response(
            {
                "success": True,
                "detail": "Account created successfully.",
                "next_step": "OTP_VERIFY",
            },
            status=status.HTTP_201_CREATED,
        )

@extend_schema(
    tags=["Auth - Account"],
    summary="Login",
    description="Login",
)
class LoginAPIView(OwnAPIView):
    serializer_class = LoginSerializer
    authentication_classes = []
    permission_classes = []

    def success_response(self, serializer):
        with transaction.atomic():
            token = serializer.get_token(self.request)
            return Response(
                {
                    "success": True,
                    "detail": "Login successful.",
                    "data": {
                        "access": str(token.access_token),
                        "refresh": str(token),
                        "user": {
                            "id": serializer.get_user().id,
                            "email": serializer.get_user().email,
                        },
                    },
                }
            )


@extend_schema(
    tags=["Auth - Account"],
    summary="Verify OTP",
    description="Verify OTP",
)
class VerifyOTPAPIView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request, *args, **kwargs) -> Response:
        try:
            serializer = VerifyOTPSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            otp = serializer.validated_data.get("otp")
            if otp.purpose == OTPPurpose.LOGIN:
                return self.login_response(serializer)
            elif otp.purpose == OTPPurpose.REGISTER:
                return self.registration_response(serializer)
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {"success": False, "detail": error}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {"success": False, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )

    def login_response(self, serializer):
        get_verified = serializer.get_verified(self.request)
        return Response({"success": True, "next_step": ("SUBMIT_PASSWORD")})

    def registration_response(self, serializer):
        token = serializer.get_token(self.request)
        return Response(
            {
                "success": True,
                "detail": "Registration successful.",
                "data": {
                    "access": str(token.access_token),
                    "refresh": str(token),
                    "user": {
                        "id": serializer.get_user().id,
                        "email": serializer.get_user().email,
                    },
                },
            }
        )


@extend_schema(
    tags=["Auth - Account"],
    summary="Resend OTP",
    description="Resend OTP",
)
class ResendOTPAPIView(OwnAPIView):
    serializer_class = ResendOTPSerializer
    authentication_classes = []
    permission_classes = []

    def success_response(self, serializer):
        serializer.resend_otp()
        return Response(
            {"success": True, "detail": "OTP re-sent successfully."},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=["Auth - Account"],
    summary="Direct Login OTP Send",
    description="Direct Login OTP Send",
)
#Direct OTP based login
class DirectLoginOTPSendView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request, *args, **kwargs) -> Response:
        try:
            data = request.data.copy()
            data["purpose"] = OTPPurpose.LOGIN
            serializer = ResendOTPSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            serializer.resend_otp()
            return Response(
                {"success": True, "detail": "OTP send for OTP based login."},
                status=status.HTTP_200_OK,
            )
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {
                    "success": False,
                    "detail": error
                }, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {
                    "success": False,
                    "detail": str(e)
                }, status=status.HTTP_400_BAD_REQUEST
            )

@extend_schema(
    tags=["Auth - Account"],
    summary="Direct Login OTP Verify",
    description="Direct Login OTP Verify",
)
class DirectLoginOTPVerifyView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request, *args, **kwargs) -> Response:
        try:
            data = request.data.copy()
            data["purpose"] = OTPPurpose.LOGIN
            serializer = VerifyOTPSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            return self.login_response(serializer)
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {"success": False, "detail": error}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {"success": False, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )
    
    def login_response(self, serializer):
        token = serializer.get_token(self.request)
        return Response(
                {
                    "success": True,
                    "detail": "Login successful.",
                    "data": {
                        "access": str(token.access_token),
                        "refresh": str(token),
                        "user": {
                            "id": serializer.get_user().id,
                            "email": serializer.get_user().email,
                        },
                    },
                }
            )


# Forget and Reset Password---
@extend_schema(
    tags=["Auth - Account"],
    summary="Forget Password",
    description="Forget Password",
)
class ForgetPasswordView(OwnAPIView):
    serializer_class = ForgetPasswordSerializer
    authentication_classes = []
    permission_classes = []

    def success_response(self, serializer):
        with transaction.atomic():
            serializer.send_otp()
            return Response(
                {
                    "success": True,
                    "detail": "Password Reset OTP Send.",
                    "email": serializer.validated_data["email"],
                    "next_step": "RESET_PASSWORD",
                }
            )

@extend_schema(
    tags=["Auth - Account"],
    summary="Reset Password",
    description="Reset Password",
)
class ResetPasswordView(OwnAPIView):
    serializer_class = ResetPasswordSerializer
    authentication_classes = []
    permission_classes = []

    def success_response(self, serializer):
        token = serializer.get_token(self.request)
        return Response(
            {
                "success": True,
                "detail": "Registration successful.",
                "data": {
                    "access": str(token.access_token),
                    "refresh": str(token),
                    "user": {
                        "id": serializer.get_user().id,
                        "email": serializer.get_user().email,
                    },
                },
            }
        )

@extend_schema(
    tags=["Auth - Account"],
    summary="Change Email",
    description="Change Email",
)
class ChangeEmailAPIView(APIView):
    serializer_class = ChangeEmailSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                serializer = self.serializer_class(
                    data=request.data, context={"request": request}
                )
                serializer.is_valid(raise_exception=True)
                serializer.save()
                return Response(
                    {"success": True, "detail": "Email updated successfully."},
                    status=status.HTTP_200_OK,
                )
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {"success": False, "detail": error}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {"success": False, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )


@extend_schema(
    tags=["Auth - Account"],
    summary="Account Delete",
    description="Account Delete",
)
class AccountDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = self.request.user
        user.delete()
        return Response(
            {"success": True, "detail": "Account Deleted successful."},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=["Auth - Account"],
    summary="Logout",
    description="Logout",
)
class LogoutAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        logout(request)
        return Response({"success": True, "detail": "Logout successful."})


@extend_schema(
    tags=["Auth - Account"],
    summary="Refresh Token",
    description="Refresh Token",
)
class RefreshTokenAPIView(TokenRefreshView):
    def post(self, request: Request, *args, **kwargs) -> Response:
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
            return Response(
                {"success": True, "data": serializer.validated_data},
                status=status.HTTP_200_OK,
            )
        except TokenError as e:
            return Response(
                {"success": False, "detail": str(e)},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        except Exception as e:
            return Response(
                {"success": False, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )


@extend_schema(
    tags=["Auth - Account"],
    summary="Verify Token",
    description="Verify Token",
)
class VerifyTokenAPIView(TokenVerifyView):
    def post(self, request, *args, **kwargs) -> Response:
        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            return Response(
                {"success": True, "detail": "Token Valid!"}, status=status.HTTP_200_OK
            )
        except ValidationError:
            error = {key: str(value[0]) for key, value in serializer.errors.items()}
            return Response(
                {"success": False, "detail": error}, status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            return Response(
                {"success": False, "detail": str(e)}, status=status.HTTP_400_BAD_REQUEST
            )


@extend_schema(
    tags=["Auth - Account"],
    summary="Change Password",
    description="Change Password",
)
class ChangePasswordView(OwnAPIView):
    serializer_class = ChangePasswordSerializer
    permission_classes = [IsAuthenticated]

    def success_response(self, serializer):
        user = serializer.change_password(self.request)
        return Response(
            {
                "success": True,
                "message": "Password changed successfully",
                "mail": user.email if user else None,
            },
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=["Auth - Account"],
    summary="Current User",
    description="Current User",
)
class CurrentUserAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        serializer = CurrentUserSerializer(user)
        return Response({
            "success": True,
            "data": serializer.data
        })


@extend_schema(
    tags=["Team"],
    summary="Accept Team Member Invitation",
    description="Accept Team Member Invitation",
)
class AcceptTeamMemberInvitation(APIView):
    permission_classes = [IsAuthenticated]
    
    def validate_invitation(self, invitation_uuid) -> TeamMemberInvite:
        from django.core import signing
        from team_dashboard.utils import resolve_team_invite_token

        try:
            invitation_uuid = resolve_team_invite_token(invitation_uuid)
        except signing.SignatureExpired as exc:
            raise ValidationError("Invitation has expired.") from exc
        except signing.BadSignature as exc:
            raise ValidationError("Invalid invitation token.") from exc
        try:
            invitation = (
                TeamMemberInvite.objects
                .select_for_update()
                .select_related("team", "team_member_object")
                .get(uuid=invitation_uuid)
            )
        except TeamMemberInvite.DoesNotExist:
            raise ValidationError("Invitation not found.")

        if invitation.invited_to != self.request.user:
            raise PermissionDenied("This invitation does not belong to you.")

        if invitation.status != TeamMemberInviteStatus.PENDING:
            raise ValidationError(f"Invite already {invitation.status.capitalize()}.")
        if invitation.expires_at < timezone.now():
            raise ValidationError("Invitation has expired.")
        return invitation
    
    def post(self, request, *args, **kwargs):
        data = request.data
        invitation_uuid = data.get("invitation_uuid", None)
        action = data.get("action", None)
        ALLOWED_ACTIONS = {
            TeamMemberInviteStatus.ACCEPT,
            TeamMemberInviteStatus.REJECT,
        }
        
        if not invitation_uuid:
            return Response(
                {
                    "success": False,
                    "message": "Invitation UUID is required."
                }, status=status.HTTP_400_BAD_REQUEST
            )
        if not action:
            return Response(
                {
                    "success": False,
                    "message": "Invitation action be submit."
                }, status=status.HTTP_400_BAD_REQUEST
            )
        if action.strip().upper() not in ALLOWED_ACTIONS:
            return Response(
                {
                    "success": False,
                    "message": "Wrong invation status submit."
                }, status=status.HTTP_400_BAD_REQUEST
            )
        
        action_status = action.strip().upper()
        with transaction.atomic():
            invitation = self.validate_invitation(invitation_uuid)
            team_member_object = invitation.team_member_object
            if (
                action_status == TeamMemberInviteStatus.ACCEPT
                and TeamMember.objects.filter(
                    team=invitation.team,
                    user=request.user,
                    status=True,
                ).exists()
            ):
                raise ValidationError("You are already a member of this team.")
            
            invitation.status = action_status
            invitation.show_popup = False
            invitation.save(update_fields=["status", "show_popup"])
            
            if action_status == TeamMemberInviteStatus.ACCEPT:
                team_member_object.status = True
                team_member_object.save(update_fields=["status"])
            else:
                team_member_object.delete()
            
            message = (
                "Team invitation accepted successfully."
                if action_status == TeamMemberInviteStatus.ACCEPT
                else "Team invitation rejected successfully."
            )
            return Response(
                {
                    "success": True,
                    "message": message
                }
            )
