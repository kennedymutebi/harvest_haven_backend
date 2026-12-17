"""URL routes for Stage 1 mobile member auth & profile endpoints."""

from django.urls import path

from authentication.mobile_views import (
    MobileChangePasswordView,
    MobileForgotPasswordView,
    MobileLoginView,
    MobileLogoutView,
    MobileProfilePhotoView,
    MobileProfileView,
    MobileRegisterView,
    MobileResetPasswordView,
    MobileTokenRefreshView,
    MobileVerifyCodeView,
)

urlpatterns = [
    path('auth/register/', MobileRegisterView.as_view(), name='mobile-register'),
    path('auth/login/', MobileLoginView.as_view(), name='mobile-login'),
    path('auth/token/refresh/', MobileTokenRefreshView.as_view(), name='mobile-token-refresh'),
    path('auth/logout/', MobileLogoutView.as_view(), name='mobile-logout'),
    path('auth/forgot-password/', MobileForgotPasswordView.as_view(), name='mobile-forgot-password'),
    path('auth/verify-code/', MobileVerifyCodeView.as_view(), name='mobile-verify-code'),
    path('auth/reset-password/', MobileResetPasswordView.as_view(), name='mobile-reset-password'),
    path('auth/change-password/', MobileChangePasswordView.as_view(), name='mobile-change-password'),
    path('profile/', MobileProfileView.as_view(), name='mobile-profile'),
    path('profile/photo/', MobileProfilePhotoView.as_view(), name='mobile-profile-photo'),
]
