from django.urls import path
from .views import (
    DashboardView, 
    DashboardBalancesView,
    SavingsTrendView, 
    WeeklyDepositView,
    RecentTransactionsView,
    TopSaversView
)

urlpatterns = [
    path('stats/', DashboardView.as_view(), name='dashboard-stats'),
    path('balances/', DashboardBalancesView.as_view(), name='dashboard-balances'),
    path('trends/', SavingsTrendView.as_view(), name='savings-trends'),
    path('weekly-deposits/', WeeklyDepositView.as_view(), name='weekly-deposits'),
    path('transactions/recent/', RecentTransactionsView.as_view(), name='recent-transactions'),
    path('top-savers/', TopSaversView.as_view(), name='top-savers'),
]