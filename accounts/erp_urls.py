from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from accounts.integrated_auth import ERPRefreshView as TokenRefreshView, ERPLogoutView as TokenBlacklistView
from accounts.views import LoginView, MeView
from accounts.database_backup import DatabaseBackup
from accounts.applications import ApplicationsView, FinanceLaunchView
from accounts.management_api import RoleViewSet, ManagedUserViewSet
from erp.views import CustomerViewSet, SupplierViewSet, ProductViewSet, SalesOrderViewSet, JobCardViewSet, UnitViewSet, health
from quotations.views import QuotationViewSet
from quotations.drafts import QuotationDraftViewSet
from quotations.wip_products import QuotationWipProducts
from erp.purchases import PurchaseOrderViewSet
from erp.finished_stock import FinishedStockSnapshot
from erp.wip_transfer import WipTransfer, WipReview
from erp.wip_monthly import WipMonthly, WipMonthlyCapabilities, WipMonthlyRestore
from erp.finished_cop import FinishedCOP
from erp.finished_stock_editor import FinishedStockEditor
from erp.finished_stock_corrections import FinishedStockCorrection
from erp.grn import GoodsReceivedNoteViewSet
from erp import production_workflow as workflow
from erp.order_drafts import DraftAPI, DraftDetail, DraftHistory
from erp.shared_entries import SharedEntries, SharedEntryDetail, SharedEntryCommands, ManagementActivity, CostingSummary, RecyclingRecords
from erp.inhouse_waste import InhouseWasteReport
from erp.labour_jobs import LabourJobReport
from erp.recycling_purchases import PurchaseReport
from erp.recycled_materials import RecycledMaterialReport

from inventory.catalog_api import SpareViewSet, ConsumableViewSet

router = DefaultRouter()
router.register('spares', SpareViewSet)
router.register('consumables', ConsumableViewSet)
router.register('customers', CustomerViewSet)
router.register('units', UnitViewSet)
router.register('suppliers', SupplierViewSet)
router.register('products', ProductViewSet)
router.register('sales-orders', SalesOrderViewSet)
router.register('purchase-orders', PurchaseOrderViewSet)
router.register('goods-received-notes', GoodsReceivedNoteViewSet)
router.register('job-cards', JobCardViewSet)
router.register('quotations', QuotationViewSet)
router.register('quotation-drafts', QuotationDraftViewSet)
router.register('roles', RoleViewSet)
router.register('users', ManagedUserViewSet)

from erp.job_drafts import JobDraftAPI, JobDraftDetail, JobDraftHistory

urlpatterns = [
    path('management/database-backup/', DatabaseBackup.as_view()),
    path('finance/', include('finance_gateway.urls')),
    path('sales/', include('erp.sales_urls')),
    path('accounting/', include('accounting.urls')),
    path('recycling/inhouse-waste/report/', InhouseWasteReport.as_view()),
    path('recycling/labour-jobs/report/', LabourJobReport.as_view()),
    path('recycling/materials/report/', RecycledMaterialReport.as_view()),
    path('recycling/purchases/report/', PurchaseReport.as_view()),
    path('costing/', CostingSummary.as_view()),
    path('recycling/<str:kind>/', RecyclingRecords.as_view()),
    path('shared-entry-commands/', SharedEntryCommands.as_view()),
    path('shared-entries/', SharedEntries.as_view()),
    path('shared-entries/<str:key>/', SharedEntryDetail.as_view()),
    path('management/activity/', ManagementActivity.as_view()),
    path('production-workflow/job-drafts/', JobDraftAPI.as_view()),
    path('production-workflow/job-drafts/<int:pk>/', JobDraftDetail.as_view()),
    path('production-workflow/job-drafts/<int:pk>/history/', JobDraftHistory.as_view()),
    path('production-workflow/order-drafts/', DraftAPI.as_view()),
    path('production-workflow/order-drafts/<int:pk>/', DraftDetail.as_view()),
    path('production-workflow/order-drafts/<int:pk>/history/', DraftHistory.as_view()),
    path('production-workflow/processes/', workflow.Processes.as_view()),
    path('production-workflow/processes/<int:process_id>/', workflow.ProcessDetail.as_view()),
    path('production-workflow/machines/', workflow.Machines.as_view()),
    path('production-workflow/operators/', workflow.Operators.as_view()),
    path('production-workflow/models/', workflow.Models.as_view()),
    path('production-workflow/orders/', workflow.Orders.as_view()),
    path('production-workflow/order-options/', workflow.OrderOptions.as_view()),
    path('production-workflow/orders/<int:pk>/allocate/', workflow.Allocate.as_view()),
    path('production-workflow/orders/<int:pk>/approve/', workflow.ApproveOrder.as_view()),
    path('production-workflow/jobs/', workflow.Jobs.as_view()),
    path('production-workflow/jobs/<int:pk>/<str:action>/', workflow.JobAction.as_view()),
    path('finished-stock/', FinishedStockSnapshot.as_view()),
    path('quotation-wip-products/', QuotationWipProducts.as_view()),
    path('work-in-progress/transfers/', WipTransfer.as_view()),
    path('work-in-progress/review/', WipReview.as_view()),
    path('work-in-progress/monthly/', WipMonthly.as_view()),
    path('work-in-progress/monthly/capabilities/', WipMonthlyCapabilities.as_view()),
    path('work-in-progress/monthly/<int:pk>/restore/', WipMonthlyRestore.as_view()),
    path('work-in-progress/monthly/<int:pk>/', WipMonthly.as_view()),
    path('finished-stock/corrections/', FinishedStockCorrection.as_view()),
    path('finished-stock/cop/', FinishedCOP.as_view()),
    path('finished-stock/items/<str:pk>/', FinishedStockEditor.as_view()),
    path('health/', health),
    path('', include('inventory.urls')),
    path('auth/login/', LoginView.as_view()),
    path('auth/refresh/', TokenRefreshView.as_view()),
    path('auth/logout/', TokenBlacklistView.as_view()),
    path('auth/me/', MeView.as_view()),
    path('auth/applications/', ApplicationsView.as_view()),
    path('auth/finance/launch/', FinanceLaunchView.as_view()),
    path('', include(router.urls)),
]


# Scope ERP defaults to these routes; public Navapack APIs retain their policy.
from django.urls.resolvers import URLResolver
from rest_framework.views import APIView
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from .integrated_auth import ERPAuthentication

class ERPPagination(PageNumberPagination):
    page_size = 50

def configure_erp_routes(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            configure_erp_routes(pattern.url_patterns)
            continue
        cls = getattr(pattern.callback, 'cls', None)
        if cls is None:
            continue
        if cls.authentication_classes is APIView.authentication_classes:
            cls.authentication_classes = [ERPAuthentication]
        if cls.permission_classes is APIView.permission_classes:
            cls.permission_classes = [IsAuthenticated]
        if cls.throttle_classes is APIView.throttle_classes:
            cls.throttle_classes = [AnonRateThrottle, UserRateThrottle]
        if issubclass(cls, GenericAPIView) and cls.pagination_class is GenericAPIView.pagination_class:
            cls.pagination_class = ERPPagination

configure_erp_routes(urlpatterns)
