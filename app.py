from flask import Flask, render_template, request, redirect, url_for, jsonify
import json, os, requests, calendar as cal_module
from datetime import datetime, date, timedelta

app = Flask(__name__)
DATA_FILE = os.path.join(os.path.dirname(__file__), 'data.json')

# ─── Helpers ──────────────────────────────────────────────────────────────────

def load_data():
    if not os.path.exists(DATA_FILE):
        default = {
            "accounts": [], "income_sources": [], "expenses": [],
            "income_transactions": [],
            "allowances": {"housing": 0.0, "healthcare": 0.0},
            "settings": {"monthly_expenses": 0.0, "zelfstandigenaftrek": 2470,
                         "mkb_percentage": 13.31, "zvw_percentage": 5.32}
        }
        save_data(default)
        return default
    with open(DATA_FILE) as f:
        data = json.load(f)
    today_str = date.today().isoformat()
    for a in data.get('accounts', []):
        a.setdefault('category', 'bank')
        a.setdefault('monthly_flow_currency', 'EUR')
        a.setdefault('date_opened', '')
    for s in data.get('income_sources', []):
        if 'vat_applicable' in s:
            s['vat_dutch'] = s.pop('vat_applicable')
        s.setdefault('vat_dutch', False)
        s.setdefault('vat_eu', False)
        s.setdefault('start_date', '')
        s.setdefault('end_date', '')
        s.setdefault('account_id', '')
        s.setdefault('billing_day', 1)
    for e in data.get('expenses', []):
        e.setdefault('date', today_str)
    data.setdefault('allowances', {"housing": 0.0, "healthcare": 0.0})
    data.setdefault('expenses', [])
    data.setdefault('income_transactions', [])
    data['settings'].setdefault('monthly_expenses', 0.0)
    return data

def save_data(data):
    with open(DATA_FILE, 'w') as f:
        json.dump(data, f, indent=2)

def next_id(items):
    return max((i['id'] for i in items), default=0) + 1

# ─── Currency ─────────────────────────────────────────────────────────────────

_rate_cache = {}

def get_rates():
    global _rate_cache
    now = datetime.now()
    cached_at = _rate_cache.get('fetched')
    if cached_at and (now - cached_at).seconds < 3600:
        return _rate_cache
    try:
        r = requests.get('https://api.frankfurter.app/latest?from=EUR&to=USD', timeout=5)
        usd = r.json()['rates']['USD']
        _rate_cache = {'EUR_TO_USD': round(usd, 4), 'USD_TO_EUR': round(1/usd, 4),
                       'source': 'live', 'fetched': now}
    except Exception:
        _rate_cache = {'EUR_TO_USD': 1.08, 'USD_TO_EUR': 0.9259,
                       'source': 'fallback', 'fetched': now}
    return _rate_cache

def to_eur(amount, currency, rates):
    return float(amount) * (rates['USD_TO_EUR'] if currency == 'USD' else 1.0)

def to_usd(amount_eur, rates):
    return float(amount_eur) * rates['EUR_TO_USD']

def as_eur_usd(amount, currency, rates):
    """Return (eur, usd) for an amount without a round-trip conversion.
    If already USD, the USD value is the original — never convert USD→EUR→USD."""
    if currency == 'USD':
        return to_eur(amount, 'USD', rates), float(amount)
    else:
        eur = float(amount)
        return eur, to_usd(eur, rates)

# ─── Period scaling ───────────────────────────────────────────────────────────

PERIOD_SCALE = {'daily': 1/30.4375, 'weekly': 1/4.3482, 'monthly': 1.0, 'yearly': 12.0}
PERIOD_SUFFIX = {'daily': '/day', 'weekly': '/week', 'monthly': '/mo', 'yearly': '/yr'}
PERIOD_LABEL  = {'daily': 'Daily', 'weekly': 'Weekly', 'monthly': 'Monthly', 'yearly': 'Yearly'}

def scale(amount, period):
    return round(float(amount) * PERIOD_SCALE.get(period, 1.0), 2)

# ─── Account helpers ───────────────────────────────────────────────────────────

CATEGORIES = ['bank', 'cash', 'investment']
CAT_LABELS  = {'bank': 'Bank Accounts', 'cash': 'Cash', 'investment': 'Investment Platforms'}
CAT_ICONS   = {'bank': 'bi-bank2', 'cash': 'bi-cash-coin', 'investment': 'bi-graph-up-arrow'}

def enrich_accounts(accounts, rates):
    out = []
    for a in accounts:
        eur, usd = as_eur_usd(a['balance'], a['currency'], rates)
        flow_cur = a.get('monthly_flow_currency', 'EUR')
        flow_eur = to_eur(a.get('monthly_flow', 0), flow_cur, rates)
        out.append({**a, 'balance_eur': round(eur, 2),
                    'balance_usd': round(usd, 2),
                    'flow_eur': round(flow_eur, 2)})
    return out

# ─── Income helpers ────────────────────────────────────────────────────────────

FREQ = {'weekly': 52/12, 'monthly': 1, 'quarterly': 1/3, 'yearly': 1/12}

def calc_income_summary(sources, rates, accounts=None):
    account_map = {}
    for a in (accounts or []):
        account_map[a['id']] = a['name']
    taxable = nontaxable = vat_dutch = vat_eu = 0.0
    enriched = []
    today = date.today()
    for s in sources:
        # Only count active sources toward summary
        start = s.get('start_date', '')
        end   = s.get('end_date', '')
        is_active = True
        if start and date.fromisoformat(start) > today:
            is_active = False
        if end and date.fromisoformat(end) < today:
            is_active = False

        monthly_native = float(s['amount']) * FREQ.get(s['frequency'], 1)
        eur, usd = as_eur_usd(monthly_native, s['currency'], rates)
        vat_rate = 0.21 if s.get('vat_dutch') else (0.09 if s.get('vat_eu') else 0.0)
        vat_amt  = eur * vat_rate

        if is_active:
            if s.get('taxable', True):
                taxable += eur
                if s.get('vat_dutch'): vat_dutch += vat_amt
                if s.get('vat_eu'):    vat_eu    += vat_amt
            else:
                nontaxable += eur

        try:
            acct_id   = int(s.get('account_id', '')) if s.get('account_id') != '' else None
            acct_name = account_map.get(acct_id, '—') if acct_id is not None else '—'
        except (ValueError, TypeError):
            acct_name = '—'

        enriched.append({**s,
            'monthly_eur':     round(eur, 2),
            'monthly_usd':     round(usd, 2),
            'vat_rate_pct':    int(vat_rate * 100),
            'vat_amount':      round(vat_amt, 2),
            'invoice_monthly': round(eur + vat_amt, 2),
            'account_name':    acct_name,
            'is_active':       is_active,
        })
    total_vat = vat_dutch + vat_eu
    return {
        'sources': enriched,
        'taxable_monthly':      round(taxable, 2),
        'nontaxable_monthly':   round(nontaxable, 2),
        'gross_monthly':        round(taxable + nontaxable, 2),
        'vat_dutch_monthly':    round(vat_dutch, 2),
        'vat_eu_monthly':       round(vat_eu, 2),
        'vat_monthly':          round(total_vat, 2),
        'vat_quarterly':        round(total_vat * 3, 2),
        'vat_dutch_quarterly':  round(vat_dutch * 3, 2),
        'vat_eu_quarterly':     round(vat_eu * 3, 2),
    }

# ─── Recurring income billing ─────────────────────────────────────────────────

def _billing_day(bd):
    """Clamp billing day to 1-28 to stay valid in all months."""
    return max(1, min(int(bd or 1), 28))

def _due_date_for_month(year, month, bd):
    try:
        return date(year, month, bd)
    except ValueError:
        return date(year, month, cal_module.monthrange(year, month)[1])

def get_all_due_periods(frequency, billing_day, start_date, end_date, today):
    """Return list of (period_key, due_date) for every billing period that:
       - falls on or after start_date
       - has a due_date <= min(end_date, today)
    This replaces the old single-period check so backfill is automatic.
    """
    bd      = _billing_day(billing_day)
    ceiling = min(end_date, today) if end_date else today
    periods = []

    if frequency == 'monthly':
        y, m = start_date.year, start_date.month
        while True:
            due = _due_date_for_month(y, m, bd)
            if due > ceiling:
                break
            if due >= start_date:
                periods.append((f"{y}-{m:02d}", due))
            m += 1
            if m > 12:
                m, y = 1, y + 1

    elif frequency == 'quarterly':
        # Billing on bd of the first month of each quarter: Jan/Apr/Jul/Oct
        y = start_date.year
        q = (start_date.month - 1) // 3 + 1
        while True:
            q_month = (q - 1) * 3 + 1
            due = _due_date_for_month(y, q_month, bd)
            if due > ceiling:
                break
            if due >= start_date:
                periods.append((f"{y}-Q{q}", due))
            q += 1
            if q > 4:
                q, y = 1, y + 1

    elif frequency == 'yearly':
        # Billing on Jan bd of each year
        for y in range(start_date.year, ceiling.year + 1):
            due = _due_date_for_month(y, 1, bd)
            if due > ceiling:
                break
            if due >= start_date:
                periods.append((str(y), due))

    elif frequency == 'weekly':
        # bd here = weekday index 0=Mon … 6=Sun
        wd = bd % 7
        # Find first occurrence of that weekday on or after start_date
        days_ahead = (wd - start_date.weekday()) % 7
        current = start_date + timedelta(days=days_ahead)
        while current <= ceiling:
            iso_year, iso_week, _ = current.isocalendar()
            periods.append((f"{iso_year}-W{iso_week:02d}", current))
            current += timedelta(weeks=1)

    return periods


def process_due_recurring(data, rates):
    """Post a transaction for every unrecorded billing period of every
    linked income source — handles full backfill from start_date to today."""
    today    = date.today()
    acct_map = {a['id']: a for a in data['accounts']}
    generated = 0

    for s in data['income_sources']:
        # ── Require a start_date and a linked account ─────────────────────────
        start_str = s.get('start_date', '')
        if not start_str:
            continue                          # can't backfill without a start date
        start_date = date.fromisoformat(start_str)
        if start_date > today:
            continue                          # not started yet

        end_str  = s.get('end_date', '')
        end_date = date.fromisoformat(end_str) if end_str else None

        try:
            acct_id = int(s.get('account_id', ''))
        except (ValueError, TypeError):
            continue
        if acct_id not in acct_map:
            continue

        acct = acct_map[acct_id]

        # ── Already-posted period keys for this source ────────────────────────
        posted = {t['period_key']
                  for t in data['income_transactions']
                  if t.get('source_id') == s['id']}

        # ── Iterate every due period from start → today ───────────────────────
        all_periods = get_all_due_periods(
            s.get('frequency', 'monthly'),
            s.get('billing_day', 1),
            start_date, end_date, today)

        amount_native = float(s['amount'])
        amount_eur    = to_eur(amount_native, s['currency'], rates)
        if s['currency'] == acct['currency']:
            amount_acct = amount_native
        elif acct['currency'] == 'EUR':
            amount_acct = amount_eur
        else:
            amount_acct = to_usd(amount_eur, rates)

        for period_key, due_date in all_periods:
            if period_key in posted:
                continue                      # already recorded, skip

            txn = {
                'id':               next_id(data['income_transactions']),
                'source_id':        s['id'],
                'source_name':      s['name'],
                'amount':           round(amount_native, 2),
                'currency':         s['currency'],
                'amount_eur':       round(amount_eur, 2),
                'amount_acct':      round(amount_acct, 2),
                'date':             due_date.isoformat(),
                'account_id':       acct_id,
                'account_name':     acct['name'],
                'account_currency': acct['currency'],
                'notes':            f"Auto-posted ({s.get('frequency','monthly')})",
                'type':             'recurring',
                'rate_used':        rates.get('EUR_TO_USD', 1.08),
                'period_key':       period_key,
            }
            data['income_transactions'].append(txn)
            posted.add(period_key)            # prevent duplicate in same run
            acct['balance'] = round(float(acct['balance']) + amount_acct, 2)
            generated += 1

    return generated

# ─── Expense helpers ───────────────────────────────────────────────────────────

def calc_expense_summary(expenses, rates, filter_year=None):
    recurring_items = []
    onetime_items   = []
    recurring_monthly_eur = onetime_total_eur = vat_reclaim_monthly = vat_reclaim_onetime = 0.0

    for e in expenses:
        eur, usd = as_eur_usd(e['amount'], e['currency'], rates)
        pct = float(e.get('vat_reclaim_pct', 0))
        vat_reclaim = (eur / (1 + pct/100)) * (pct/100) if (pct > 0 and e.get('work_related')) else 0.0

        base = {**e, 'amount_eur': round(eur, 2), 'amount_usd': round(usd, 2),
                'vat_reclaim': round(vat_reclaim, 2)}

        if e.get('type') == 'one_time':
            if filter_year:
                exp_date = e.get('date', '')
                if exp_date and int(exp_date[:4]) != filter_year:
                    continue
            onetime_total_eur   += eur
            vat_reclaim_onetime += vat_reclaim
            onetime_items.append({**base, 'monthly_eur': 0, 'monthly_usd': 0, 'vat_reclaim_monthly': 0})
        else:
            freq = FREQ.get(e.get('frequency', 'monthly'), 1)
            monthly_eur = eur * freq
            monthly_usd = usd * freq   # same currency scaling, no extra conversion
            monthly_vat = vat_reclaim * freq
            recurring_monthly_eur += monthly_eur
            vat_reclaim_monthly   += monthly_vat
            recurring_items.append({**base, 'monthly_eur': round(monthly_eur, 2),
                                    'monthly_usd': round(monthly_usd, 2),
                                    'vat_reclaim_monthly': round(monthly_vat, 2)})

    vat_reclaim_quarterly = vat_reclaim_monthly * 3 + vat_reclaim_onetime
    return {
        'recurring': recurring_items, 'onetime': onetime_items,
        'recurring_monthly_eur': round(recurring_monthly_eur, 2),
        'onetime_total_eur':     round(onetime_total_eur, 2),
        'vat_reclaim_monthly':   round(vat_reclaim_monthly, 2),
        'vat_reclaim_quarterly': round(vat_reclaim_quarterly, 2),
        'vat_reclaim_onetime':   round(vat_reclaim_onetime, 2),
    }

# ─── Dutch tax ────────────────────────────────────────────────────────────────

def calc_dutch_tax(annual_gross_eur, settings):
    gross = float(annual_gross_eur)
    if gross <= 0:
        return {k: 0 for k in ['gross','zelf','after_zelf','mkb','taxable',
                                'income_tax','zvw','total_tax','net','effective_rate','monthly_net']}
    zelf       = min(float(settings.get('zelfstandigenaftrek', 2470)), gross)
    after_zelf = gross - zelf
    mkb        = after_zelf * float(settings.get('mkb_percentage', 13.31)) / 100
    taxable    = after_zelf - mkb
    B1         = 38441
    income_tax = taxable * 0.3697 if taxable <= B1 else B1*0.3697 + (taxable-B1)*0.4950
    zvw        = min(gross, 71628) * float(settings.get('zvw_percentage', 5.32)) / 100
    total_tax  = income_tax + zvw
    net        = gross - total_tax
    return {
        'gross': round(gross, 2), 'zelf': round(zelf, 2), 'after_zelf': round(after_zelf, 2),
        'mkb': round(mkb, 2), 'taxable': round(taxable, 2), 'income_tax': round(income_tax, 2),
        'zvw': round(zvw, 2), 'total_tax': round(total_tax, 2), 'net': round(net, 2),
        'effective_rate': round(total_tax/gross*100, 1), 'monthly_net': round(net/12, 2),
    }

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    data       = load_data()
    rates      = get_rates()
    settings   = data['settings']
    allowances = data.get('allowances', {'housing': 0.0, 'healthcare': 0.0})

    period      = request.args.get('period', 'monthly')
    if period not in PERIOD_SCALE:
        period = 'monthly'
    today       = date.today()
    filter_year = int(request.args.get('year', today.year))
    avail_years = list(range(today.year - 2, today.year + 3))

    inc = calc_income_summary(data['income_sources'], rates, data['accounts'])
    exp = calc_expense_summary(data.get('expenses', []), rates, filter_year)
    tax = calc_dutch_tax(inc['taxable_monthly'] * 12, settings)

    monthly_allowances = float(allowances.get('housing', 0)) + float(allowances.get('healthcare', 0))
    monthly_net        = tax['monthly_net'] + inc['nontaxable_monthly'] + monthly_allowances
    other_expenses     = float(settings.get('monthly_expenses', 0))
    total_monthly_exp  = exp['recurring_monthly_eur'] + other_expenses
    monthly_savings    = monthly_net - total_monthly_exp
    net_monthly_vat    = inc['vat_monthly'] - exp['vat_reclaim_monthly']

    total_eur = sum(to_eur(a['balance'], a['currency'], rates) for a in data['accounts'])
    if filter_year > today.year:
        months_to_end = (filter_year - today.year) * 12 + (12 - today.month + 1)
    elif filter_year == today.year:
        months_to_end = 13 - today.month
    else:
        months_to_end = 0
    year_end = total_eur + monthly_savings * months_to_end

    savings_rate    = round(monthly_savings / inc['gross_monthly'] * 100, 1) if inc['gross_monthly'] > 0 else 0
    MILESTONES      = [10000, 25000, 50000, 75000, 100000, 150000, 200000, 250000, 500000, 1000000]
    next_milestone  = next((m for m in MILESTONES if m > total_eur), None)
    if next_milestone and monthly_savings > 0:
        months_to_milestone = round((next_milestone - total_eur) / monthly_savings)
        years_to_milestone  = round(months_to_milestone / 12, 1)
    else:
        months_to_milestone = years_to_milestone = None

    monthly_tax_paid = round(tax['total_tax'] / 12, 2)

    return render_template('index.html',
        rates=rates, period=period, filter_year=filter_year, avail_years=avail_years,
        period_suffix=PERIOD_SUFFIX[period], period_label=PERIOD_LABEL[period],
        display_net=scale(monthly_net, period),
        display_net_usd=scale(to_usd(monthly_net, rates), period),
        display_expenses=scale(total_monthly_exp, period),
        display_savings=scale(monthly_savings, period),
        display_vat=scale(net_monthly_vat, period),
        display_vat_income=scale(inc['vat_monthly'], period),
        display_vat_reclaim=scale(exp['vat_reclaim_monthly'], period),
        monthly_net=round(monthly_net, 2),
        monthly_gross=inc['gross_monthly'],
        monthly_taxable=inc['taxable_monthly'],
        monthly_nontaxable=inc['nontaxable_monthly'],
        monthly_tax_paid=monthly_tax_paid,
        monthly_allowances=round(monthly_allowances, 2),
        monthly_savings=round(monthly_savings, 2),
        total_eur=round(total_eur, 2),
        total_usd=round(to_usd(total_eur, rates), 2),
        year_end=round(year_end, 2),
        year_end_usd=round(to_usd(year_end, rates), 2),
        months_to_end=months_to_end,
        savings_rate=savings_rate,
        next_milestone=next_milestone,
        months_to_milestone=months_to_milestone,
        years_to_milestone=years_to_milestone,
        vat_dutch_quarterly=inc['vat_dutch_quarterly'],
        vat_eu_quarterly=inc['vat_eu_quarterly'],
        net_vat_quarterly=round(inc['vat_quarterly'] - exp['vat_reclaim_quarterly'], 2),
        tax_effective=tax['effective_rate'],
        account_count=len(data['accounts']),
        income_count=len(data['income_sources']),
        expense_count=len(data.get('expenses', [])),
        allowances=allowances,
        monthly_expenses_listed=exp['recurring_monthly_eur'],
        monthly_expenses_other=other_expenses,
        current_year=today.year,
    )

@app.route('/accounts', methods=['GET', 'POST'])
def accounts():
    data  = load_data()
    rates = get_rates()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            data['accounts'].append({
                'id': next_id(data['accounts']),
                'name': request.form['name'],
                'category': request.form['category'],
                'balance': float(request.form['balance']),
                'currency': request.form['currency'],
                'type': request.form['type'],
                'monthly_flow': float(request.form.get('monthly_flow') or 0),
                'monthly_flow_currency': request.form.get('monthly_flow_currency', 'EUR'),
                'date_opened': request.form.get('date_opened', ''),
                'notes': request.form.get('notes', ''),
            })
            save_data(data)
        elif action == 'edit':
            aid = int(request.form['id'])
            for a in data['accounts']:
                if a['id'] == aid:
                    a.update({
                        'name': request.form['name'],
                        'category': request.form['category'],
                        'balance': float(request.form['balance']),
                        'currency': request.form['currency'],
                        'type': request.form['type'],
                        'monthly_flow': float(request.form.get('monthly_flow') or 0),
                        'monthly_flow_currency': request.form.get('monthly_flow_currency', 'EUR'),
                        'date_opened': request.form.get('date_opened', ''),
                        'notes': request.form.get('notes', ''),
                    })
                    break
            save_data(data)
        elif action == 'delete':
            aid = int(request.form['id'])
            data['accounts'] = [a for a in data['accounts'] if a['id'] != aid]
            save_data(data)
        return redirect(url_for('accounts'))
    enriched        = enrich_accounts(data['accounts'], rates)
    by_cat          = {c: [a for a in enriched if a.get('category') == c] for c in CATEGORIES}
    totals          = {c: round(sum(a['balance_eur'] for a in by_cat[c]), 2) for c in CATEGORIES}
    grand_total_eur = round(sum(a['balance_eur'] for a in enriched), 2)

    # Group transactions by account_id, most recent first
    txns_by_account = {}
    for t in sorted(data.get('income_transactions', []),
                    key=lambda x: x.get('date', ''), reverse=True):
        aid = t.get('account_id')
        if aid not in txns_by_account:
            txns_by_account[aid] = []
        txns_by_account[aid].append(t)

    return render_template('accounts.html',
        by_cat=by_cat, all_accounts=enriched, cat_labels=CAT_LABELS, cat_icons=CAT_ICONS,
        totals=totals, grand_total_eur=grand_total_eur,
        grand_total_usd=round(to_usd(grand_total_eur, rates), 2),
        txns_by_account=txns_by_account, rates=rates)

@app.route('/income', methods=['GET', 'POST'])
def income():
    data  = load_data()
    rates = get_rates()

    if request.method == 'POST':
        action = request.form.get('action')

        # ── Income Sources ────────────────────────────────────────────────────
        if action == 'add_income':
            try:
                acct_id = int(request.form['account_id']) if request.form.get('account_id') else ''
            except (ValueError, TypeError):
                acct_id = ''
            data['income_sources'].append({
                'id':          next_id(data['income_sources']),
                'name':        request.form['name'],
                'amount':      float(request.form['amount']),
                'currency':    request.form['currency'],
                'frequency':   request.form['frequency'],
                'taxable':     request.form.get('taxable') == 'on',
                'vat_dutch':   request.form.get('vat_dutch') == 'on',
                'vat_eu':      request.form.get('vat_eu') == 'on',
                'start_date':  request.form.get('start_date', ''),
                'end_date':    request.form.get('end_date', ''),
                'account_id':  acct_id,
                'billing_day': int(request.form.get('billing_day') or 1),
                'notes':       request.form.get('notes', ''),
            })
            save_data(data)

        elif action == 'edit_income':
            sid = int(request.form['id'])
            try:
                acct_id = int(request.form['account_id']) if request.form.get('account_id') else ''
            except (ValueError, TypeError):
                acct_id = ''
            for s in data['income_sources']:
                if s['id'] == sid:
                    s.update({
                        'name':        request.form['name'],
                        'amount':      float(request.form['amount']),
                        'currency':    request.form['currency'],
                        'frequency':   request.form['frequency'],
                        'taxable':     request.form.get('taxable') == 'on',
                        'vat_dutch':   request.form.get('vat_dutch') == 'on',
                        'vat_eu':      request.form.get('vat_eu') == 'on',
                        'start_date':  request.form.get('start_date', ''),
                        'end_date':    request.form.get('end_date', ''),
                        'account_id':  acct_id,
                        'billing_day': int(request.form.get('billing_day') or 1),
                        'notes':       request.form.get('notes', ''),
                    })
                    break
            save_data(data)

        elif action in ('delete', 'delete_income'):
            sid = int(request.form['id'])
            data['income_sources'] = [s for s in data['income_sources'] if s['id'] != sid]
            save_data(data)

        elif action == 'update_allowances':
            data['allowances'] = {
                'housing':    float(request.form.get('housing', 0) or 0),
                'healthcare': float(request.form.get('healthcare', 0) or 0),
            }
            save_data(data)

        # ── Transaction Ledger ────────────────────────────────────────────────
        elif action == 'process_recurring':
            process_due_recurring(data, rates)
            save_data(data)

        elif action == 'add_transaction':
            try:
                acct_id = int(request.form['account_id'])
            except (ValueError, TypeError):
                acct_id = None
            amount      = float(request.form['amount'])
            currency    = request.form['currency']
            amount_eur  = to_eur(amount, currency, rates)
            acct        = next((a for a in data['accounts'] if a['id'] == acct_id), None)
            amount_acct = 0.0
            if acct:
                # If currencies match, use the original amount — no round-trip conversion
                if currency == acct['currency']:
                    amount_acct = amount
                elif acct['currency'] == 'EUR':
                    amount_acct = amount_eur
                else:
                    amount_acct = to_usd(amount_eur, rates)
                acct['balance'] = round(float(acct['balance']) + amount_acct, 2)
            txn_date = request.form.get('date') or date.today().isoformat()
            data['income_transactions'].append({
                'id':               next_id(data['income_transactions']),
                'source_id':        None,
                'source_name':      request.form.get('name', 'Manual Income'),
                'amount':           round(amount, 2),
                'currency':         currency,
                'amount_eur':       round(amount_eur, 2),
                'amount_acct':      round(amount_acct, 2),
                'date':             txn_date,
                'account_id':       acct_id,
                'account_name':     acct['name'] if acct else '—',
                'account_currency': acct['currency'] if acct else 'EUR',
                'notes':            request.form.get('notes', ''),
                'type':             'one_time',
                'rate_used':        rates.get('EUR_TO_USD', 1.08),
                'period_key':       None,
            })
            save_data(data)

        elif action == 'delete_transaction':
            tid = int(request.form['id'])
            txn = next((t for t in data['income_transactions'] if t['id'] == tid), None)
            if txn:
                # Reverse the amount from the linked account
                acct = next((a for a in data['accounts'] if a['id'] == txn.get('account_id')), None)
                if acct:
                    acct['balance'] = round(float(acct['balance']) - float(txn.get('amount_acct', 0)), 2)
                data['income_transactions'] = [t for t in data['income_transactions'] if t['id'] != tid]
            save_data(data)

        return redirect(url_for('income'))

    # ── GET ───────────────────────────────────────────────────────────────────
    inc                = calc_income_summary(data['income_sources'], rates, data['accounts'])
    allowances         = data.get('allowances', {'housing': 0.0, 'healthcare': 0.0})
    monthly_allowances = float(allowances.get('housing', 0)) + float(allowances.get('healthcare', 0))
    transactions       = sorted(data.get('income_transactions', []),
                                key=lambda t: t.get('date', ''), reverse=True)
    # Totals for ledger header
    total_received_eur = round(sum(t.get('amount_eur', 0) for t in transactions), 2)

    return render_template('income.html',
        inc=inc,
        allowances=allowances,
        monthly_allowances=round(monthly_allowances, 2),
        rates=rates,
        all_accounts=data['accounts'],
        transactions=transactions,
        total_received_eur=total_received_eur,
    )

@app.route('/expenses', methods=['GET', 'POST'])
def expenses():
    data  = load_data()
    rates = get_rates()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            data['expenses'].append({
                'id': next_id(data['expenses']),
                'name': request.form['name'],
                'amount': float(request.form['amount']),
                'currency': request.form['currency'],
                'type': request.form['type'],
                'frequency': request.form.get('frequency', 'monthly'),
                'work_related': request.form.get('work_related') == 'on',
                'vat_reclaim_pct': float(request.form.get('vat_reclaim_pct') or 0),
                'date': request.form.get('date', date.today().isoformat()),
                'notes': request.form.get('notes', ''),
            })
            save_data(data)
        elif action == 'edit':
            eid = int(request.form['id'])
            for e in data['expenses']:
                if e['id'] == eid:
                    e.update({
                        'name': request.form['name'],
                        'amount': float(request.form['amount']),
                        'currency': request.form['currency'],
                        'type': request.form['type'],
                        'frequency': request.form.get('frequency', 'monthly'),
                        'work_related': request.form.get('work_related') == 'on',
                        'vat_reclaim_pct': float(request.form.get('vat_reclaim_pct') or 0),
                        'date': request.form.get('date', date.today().isoformat()),
                        'notes': request.form.get('notes', ''),
                    })
                    break
            save_data(data)
        elif action == 'delete':
            eid = int(request.form['id'])
            data['expenses'] = [e for e in data['expenses'] if e['id'] != eid]
            save_data(data)
        return redirect(url_for('expenses'))
    exp = calc_expense_summary(data['expenses'], rates)
    return render_template('expenses.html', exp=exp, rates=rates)

@app.route('/tax')
def tax():
    data     = load_data()
    rates    = get_rates()
    settings = data['settings']
    inc      = calc_income_summary(data['income_sources'], rates, data['accounts'])
    exp      = calc_expense_summary(data.get('expenses', []), rates)
    breakdown = calc_dutch_tax(inc['taxable_monthly'] * 12, settings)
    net_vat_quarterly = inc['vat_quarterly'] - exp['vat_reclaim_quarterly']
    return render_template('tax.html', tax=breakdown, inc=inc, exp=exp, settings=settings,
                           annual_taxable=round(inc['taxable_monthly']*12, 2),
                           net_vat_quarterly=round(net_vat_quarterly, 2))

@app.route('/projections')
def projections():
    data       = load_data()
    rates      = get_rates()
    settings   = data['settings']
    allowances = data.get('allowances', {'housing': 0.0, 'healthcare': 0.0})
    inc                = calc_income_summary(data['income_sources'], rates, data['accounts'])
    exp                = calc_expense_summary(data.get('expenses', []), rates)
    tax                = calc_dutch_tax(inc['taxable_monthly'] * 12, settings)
    monthly_allowances = float(allowances.get('housing', 0)) + float(allowances.get('healthcare', 0))
    monthly_net        = tax['monthly_net'] + inc['nontaxable_monthly'] + monthly_allowances
    total_monthly_exp  = exp['recurring_monthly_eur'] + float(settings.get('monthly_expenses', 0))
    monthly_savings    = monthly_net - total_monthly_exp
    current_savings    = sum(to_eur(a['balance'], a['currency'], rates) for a in data['accounts'])
    today_str          = date.today().isoformat()
    return render_template('projections.html',
        monthly_savings=round(monthly_savings, 2), monthly_net=round(monthly_net, 2),
        monthly_expenses=round(total_monthly_exp, 2), current_savings=round(current_savings, 2),
        inc_sources=inc['sources'], today_str=today_str,
        rates=rates)

@app.route('/settings', methods=['POST'])
def settings():
    data = load_data()
    data['settings']['monthly_expenses'] = float(request.form.get('monthly_expenses') or 0)
    for key in ['zelfstandigenaftrek', 'mkb_percentage', 'zvw_percentage']:
        if request.form.get(key):
            data['settings'][key] = float(request.form[key])
    save_data(data)
    return redirect(request.referrer or url_for('index'))

@app.route('/api/rates')
def api_rates():
    return jsonify(get_rates())

@app.route('/api/projection-data')
def api_projection_data():
    data       = load_data()
    rates      = get_rates()
    settings   = data['settings']
    allowances = data.get('allowances', {'housing': 0.0, 'healthcare': 0.0})
    monthly_allowances  = float(allowances.get('housing', 0)) + float(allowances.get('healthcare', 0))
    exp                 = calc_expense_summary(data.get('expenses', []), rates)
    recurring_exp_eur   = exp['recurring_monthly_eur']
    fixed_exp_eur       = float(settings.get('monthly_expenses', 0))

    today           = date.today()
    current_savings = sum(to_eur(a['balance'], a['currency'], rates) for a in data['accounts'])

    # Pre-parse start/end dates once for all sources
    sources_parsed = []
    for s in data['income_sources']:
        start_str = s.get('start_date', '')
        end_str   = s.get('end_date', '')
        sources_parsed.append({
            **s,
            '_start': date.fromisoformat(start_str) if start_str else None,
            '_end':   date.fromisoformat(end_str)   if end_str   else None,
        })

    labels, savings_eur, savings_usd = [], [], []
    balance = current_savings

    for i in range(61):
        total_months = today.month - 1 + i
        y = today.year + total_months // 12
        m = total_months % 12 + 1
        month_start = date(y, m, 1)   # first day of this projected month

        labels.append(f"{y}-{m:02d}")
        savings_eur.append(round(balance, 2))
        savings_usd.append(round(to_usd(balance, rates), 2))

        # Sum income from sources active this month
        taxable_eur    = 0.0
        nontaxable_eur = 0.0
        for s in sources_parsed:
            # Active if: start month <= this month AND (no end OR end month >= this month)
            src_start = s['_start']
            src_end   = s['_end']
            if src_start and date(src_start.year, src_start.month, 1) > month_start:
                continue  # hasn't started yet
            if src_end and date(src_end.year, src_end.month, 1) < month_start:
                continue  # already ended

            monthly_native = float(s['amount']) * FREQ.get(s.get('frequency', 'monthly'), 1)
            monthly_eur    = to_eur(monthly_native, s.get('currency', 'EUR'), rates)

            if s.get('taxable', True):
                taxable_eur    += monthly_eur
            else:
                nontaxable_eur += monthly_eur

        # Dutch tax on annualised taxable income → back to monthly net
        tax         = calc_dutch_tax(taxable_eur * 12, settings)
        monthly_net = tax['monthly_net'] + nontaxable_eur + monthly_allowances

        balance += monthly_net - recurring_exp_eur - fixed_exp_eur

    # Milestone values read directly from the simulated curve
    milestones = {}
    for yr in range(1, 6):
        idx = min(yr * 12, len(savings_eur) - 1)
        eur_val = savings_eur[idx]
        milestones[f'{yr}yr'] = {'eur': eur_val, 'usd': round(to_usd(eur_val, rates), 2)}

    return jsonify({
        'labels':         labels,
        'savings_eur':    savings_eur,
        'savings_usd':    savings_usd,
        'milestones':     milestones,
    })

if __name__ == '__main__':
    print("\n" + "─"*52)
    print("  💰 Finance Calc  →  http://localhost:5001")
    print("─"*52 + "\n")
    app.run(debug=True, port=5001)
