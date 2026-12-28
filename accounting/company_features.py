"""Company-scoped statutory profiles. Posted vouchers retain their original tax evidence."""
from uuid import uuid4
from django.db import transaction
from rest_framework.response import Response
from .api import AccountingAPIView
from .models import Book
from .services import require
from .views import access


def profile(book):
    country='IN' if book.currency=='INR' else 'UG' if book.currency=='UGX' else ''
    return {'country':country,'taxProfile':'IN_GST_TDS' if country=='IN' else 'UG_VAT_LED' if country=='UG' else '',
            'registrationName':book.company,'tin':'','gstin':'','pan':'','tan':'','stateCode':'',**book.feature_settings}


class CompanyFeatures(AccountingAPIView):
    def get(self,request):
        access(request.user)
        book=Book.objects.get()
        return Response({'company':book.company,'currency':book.currency,'version':book.feature_version,'settings':profile(book),
                         'canConfigure':request.user.is_superuser or request.user.effective_role=='admin'})

    @transaction.atomic
    def post(self,request):
        access(request.user,admin=True)
        book=Book.objects.select_for_update().get()
        require(type(request.data.get('expectedVersion')) is int,'Reload company settings before saving.')
        if request.data['expectedVersion']!=book.feature_version:
            return Response({'detail':'Company settings changed. Reload before saving.'},status=409)
        settings=request.data.get('settings')
        allowed={'country','taxProfile','registrationName','tin','gstin','pan','tan','stateCode'}
        require(isinstance(settings,dict) and set(settings)==allowed,'Supply the company statutory profile fields.')
        require(all(isinstance(value,str) for value in settings.values()),'Company registration fields must be text.')
        settings={key:value.strip() for key,value in settings.items()}
        require(settings['country'] in {'UG','IN'},'Select Uganda or India.')
        expected='UG_VAT_LED' if settings['country']=='UG' else 'IN_GST_TDS'
        require(settings['taxProfile']==expected,'The tax profile must match the company country.')
        limits={'registrationName':200,'tin':50,'gstin':15,'pan':10,'tan':10,'stateCode':2}
        require(all(len(settings[key])<=limit for key,limit in limits.items()),'A company registration field is too long.')
        require(not settings['stateCode'] or len(settings['stateCode'])==2 and settings['stateCode'].isdigit(),'Use a two-digit Indian state code.')
        if settings['country']=='UG':
            require(not any(settings[key] for key in ('gstin','pan','tan','stateCode')),'Indian registration fields apply only to Indian companies.')
        else:
            require(not settings['tin'],'Use the GSTIN/PAN/TAN fields for Indian registrations.')
        before=profile(book);book.feature_settings=settings;book.feature_version+=1;book.save(update_fields=['feature_settings','feature_version'])
        from erp.models import SharedEntry,EntryRevision
        from erp.shared_entries import canonical
        content={'companyId':book.pk,'before':before,'after':settings}
        entry,_=SharedEntry.objects.get_or_create(key=f'accounting-features-{book.pk}',defaults={'content':content,'version':book.feature_version,'updated_by':request.user})
        entry.content=content;entry.version=book.feature_version;entry.updated_by=request.user;entry.save()
        EntryRevision.objects.create(entry=entry,version=book.feature_version,command_id=uuid4(),content=content,content_hash=canonical(content),actor=request.user)
        return self.get(request)
