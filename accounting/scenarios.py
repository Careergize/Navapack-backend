from decimal import Decimal
from uuid import UUID

from django.db import transaction
from rest_framework.response import Response

from .api import AccountingAPIView
from .models import Account, Book, ReversingJournal, ReportingScenario
from .reports import report
from .services import day, dec, require, text
from .views import access


def journal_data(j):
    return {'id': j.pk, 'number': j.number, 'date': str(j.date),
            'until': str(j.applicable_until), 'narration': j.narration,
            'lines': j.lines, 'cancelled': j.cancelled}


def scenario_data(s):
    return {'id': s.pk, 'name': s.name, 'includeActuals': s.include_actuals,
            'includeReversing': s.include_reversing}


class Scenarios(AccountingAPIView):
    def get(self, request):
        access(request.user)
        book = Book.objects.first()
        require(book is not None, 'Configure the accounting book first.')
        journals = list(ReversingJournal.objects.order_by('date', 'number'))
        scenarios = list(ReportingScenario.objects.order_by('name'))
        result = {'journals': [journal_data(j) for j in journals],
                  'scenarios': [scenario_data(s) for s in scenarios]}
        if request.query_params.get('end'):
            end = day(request.query_params['end'])
            start = day(request.query_params.get('start', str(book.start_date)))
            require(start <= end, 'The period end must follow the start.')
            sid = request.query_params.get('scenario')
            require(str(sid or '').isdigit(), 'Select a scenario.')
            scenario = ReportingScenario.objects.filter(pk=int(sid)).first()
            require(scenario is not None, 'Select a valid scenario.')
            actual = {r['code']: Decimal(r['balance']) for r in report(str(start), str(end))['trialBalance']} if scenario.include_actuals else {}
            active = [j for j in journals if not j.cancelled and j.date <= end <= j.applicable_until] if scenario.include_reversing else []
            projected = {}
            for j in active:
                for line in j.lines:
                    code = line['account']
                    projected[code] = projected.get(code, Decimal(0)) + Decimal(line['debit']) - Decimal(line['credit'])
            result['preview'] = [{'code': a.pk, 'name': a.name, 'actual': str(actual.get(a.pk, Decimal(0))),
                                  'adjustment': str(projected.get(a.pk, Decimal(0))),
                                  'balance': str(actual.get(a.pk, Decimal(0)) + projected.get(a.pk, Decimal(0)))}
                                 for a in Account.objects.order_by('code') if actual.get(a.pk) or projected.get(a.pk)]
            result['applied'] = [j.pk for j in active]
        return Response(result)

    @transaction.atomic
    def post(self, request):
        access(request.user, write=True)
        book = Book.objects.select_for_update().first()
        require(book is not None, 'Configure the accounting book first.')
        p = request.data
        action = p.get('action')
        if action == 'save-scenario':
            name = text(p.get('name'), 150)
            require(type(p.get('includeActuals')) is bool and type(p.get('includeReversing')) is bool, 'Choose scenario options.')
            obj = ReportingScenario.objects.filter(pk=p.get('id')).first() if p.get('id') else None
            require(not p.get('id') or obj is not None, 'Scenario not found.')
            require(not ReportingScenario.objects.filter(name__iexact=name).exclude(pk=obj.pk if obj else None).exists(), 'Scenario name already exists.')
            obj = obj or ReportingScenario()
            obj.name = name
            obj.include_actuals = p['includeActuals']
            obj.include_reversing = p['includeReversing']
            obj.save()
            return Response(scenario_data(obj))
        if action == 'cancel-journal':
            obj = ReversingJournal.objects.filter(pk=p.get('id')).first()
            require(obj is not None and not obj.cancelled, 'Journal is unavailable.')
            obj.cancelled = True
            obj.save(update_fields=['cancelled'])
            return Response(journal_data(obj))
        require(action == 'save-journal', 'Choose a valid action.')
        number = text(p.get('number'), 60)
        when, until = day(p.get('date')), day(p.get('until'))
        require(book.start_date <= when <= until, 'Enter a valid date and applicable-until date after cutover.')
        narration = p.get('narration', '')
        require(isinstance(narration, str) and len(narration) <= 4000, 'Narration is too long.')
        rows = p.get('lines')
        require(isinstance(rows, list) and 2 <= len(rows) <= 500, 'Enter at least two journal lines.')
        lines = []
        balance = Decimal(0)
        for row in rows:
            require(isinstance(row, dict), 'Invalid journal line.')
            a = Account.objects.filter(pk=row.get('account')).first()
            require(a is not None and not a.control, 'Select a non-control ledger in this company.')
            debit, credit = dec(row.get('debit') or '0'), dec(row.get('credit') or '0')
            require((debit > 0) != (credit > 0), 'Enter either a debit or credit on each line.')
            balance += debit - credit
            lines.append({'account': a.pk, 'debit': str(debit), 'credit': str(credit)})
        require(balance == 0, 'Debits and credits must balance.')
        obj = ReversingJournal.objects.filter(pk=p.get('id')).first() if p.get('id') else None
        require(not p.get('id') or (obj is not None and not obj.cancelled), 'Journal is unavailable.')
        if not obj:
            try:
                command = UUID(str(p.get('commandId')))
            except (ValueError, TypeError):
                require(False, 'Enter a valid command ID.')
            existing = ReversingJournal.objects.filter(command=command).first()
            if existing:
                require(existing.actor_id == request.user.pk and existing.number == number and existing.date == when
                        and existing.applicable_until == until and existing.lines == lines and existing.narration == narration,
                        'This command was already used.')
                return Response(journal_data(existing))
            obj = ReversingJournal(command=command, actor=request.user)
        require(not ReversingJournal.objects.filter(number__iexact=number).exclude(pk=obj.pk).exists(), 'Journal number already exists.')
        obj.number, obj.date, obj.applicable_until = number, when, until
        obj.narration, obj.lines = narration, lines
        obj.save()
        return Response(journal_data(obj), status=201)
