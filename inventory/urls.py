from django.urls import path
from .maintenance_views import CompleteJob, JobPDF, JobRegister
from .machine_views import MachineProductionEntries, InventoryMachines, InventoryMachineDetail
from .views import InventorySnapshot, RawMovementCreate, ProcurementPlanSave, ProcurementSnapshot

from .raw_exports import RawInventoryExport

urlpatterns = [
    path('machine-preventives/', JobRegister.as_view()),
    path('machine-preventives/<int:pk>/complete/', CompleteJob.as_view()),
    path('machine-preventives/<int:pk>/pdf/', JobPDF.as_view()),
    path('raw-inventory/export/', RawInventoryExport.as_view()),
    path('machines/', InventoryMachines.as_view()),
    path('machines/<int:machine_id>/', InventoryMachineDetail.as_view()),
    path('machine-production/', MachineProductionEntries.as_view()),
    path('raw-inventory/', InventorySnapshot.as_view()),
    path('raw-inventory/movements/', RawMovementCreate.as_view()),
    path('procurement-plans/', ProcurementSnapshot.as_view()),
    path('procurement-plans/<str:material_id>/', ProcurementPlanSave.as_view()),
]
