from decimal import Decimal

from django.db import connection
from django.db.models import Count, Max, Sum

from .models import KhataEntry, Payment

ZERO = Decimal("0.00")


def _amount(value):
    return value if value is not None else ZERO


def get_customer_account_summary(business, customer):
    purchases = KhataEntry.objects.filter(
        business=business,
        customer=customer,
        status=KhataEntry.Status.POSTED,
    )
    payments = Payment.objects.filter(
        business=business,
        customer=customer,
        status=Payment.Status.POSTED,
    )
    purchase_data = purchases.aggregate(
        total=Sum("total_amount"),
        count=Count("id"),
        last_date=Max("entry_date"),
    )
    payment_data = payments.aggregate(
        total=Sum("amount"),
        count=Count("id"),
        last_date=Max("payment_date"),
    )
    purchases_total = _amount(purchase_data["total"])
    payments_total = _amount(payment_data["total"])
    balance = purchases_total - payments_total
    last_dates = [
        value for value in (purchase_data["last_date"], payment_data["last_date"])
        if value is not None
    ]
    return {
        "customer_id": str(customer.pk),
        "purchases_total": purchases_total,
        "payments_total": payments_total,
        "outstanding_balance": balance,
        "outstanding_amount": max(balance, ZERO),
        "customer_advance": max(-balance, ZERO),
        "account_status": "CREDIT" if balance > ZERO else "ADVANCE" if balance < ZERO else "SETTLED",
        "purchase_count": purchase_data["count"] or 0,
        "payment_count": payment_data["count"] or 0,
        "last_transaction_date": max(last_dates) if last_dates else None,
    }


def get_business_payment_summary(business, start_date=None, end_date=None):
    payments = Payment.objects.filter(business=business)
    if start_date:
        payments = payments.filter(payment_date__gte=start_date)
    if end_date:
        payments = payments.filter(payment_date__lte=end_date)
    posted = payments.filter(status=Payment.Status.POSTED)
    total_data = posted.aggregate(total=Sum("amount"), count=Count("id"))
    methods = {
        item["payment_method"]: item["total"]
        for item in posted.values("payment_method").annotate(total=Sum("amount"))
    }

    customer_purchases = (
        KhataEntry.objects.filter(
            business=business,
            status=KhataEntry.Status.POSTED,
        )
        .values("customer_id")
        .annotate(total=Sum("total_amount"))
    )
    customer_payments = (
        Payment.objects.filter(
            business=business,
            status=Payment.Status.POSTED,
        )
        .values("customer_id")
        .annotate(total=Sum("amount"))
    )
    purchases_by_customer = {
        row["customer_id"]: _amount(row["total"]) for row in customer_purchases
    }
    payments_by_customer = {
        row["customer_id"]: _amount(row["total"]) for row in customer_payments
    }
    customer_ids = set(purchases_by_customer) | set(payments_by_customer)
    balances = (
        purchases_by_customer.get(customer_id, ZERO)
        - payments_by_customer.get(customer_id, ZERO)
        for customer_id in customer_ids
    )
    outstanding_total = ZERO
    customer_advance_total = ZERO
    for balance in balances:
        if balance > ZERO:
            outstanding_total += balance
        elif balance < ZERO:
            customer_advance_total -= balance
    return {
        "total_collected": _amount(total_data["total"]),
        "payment_count": total_data["count"] or 0,
        "by_method": {
            method: _amount(methods.get(method))
            for method in Payment.Method.values
        },
        "outstanding_total": outstanding_total,
        "customer_advance_total": customer_advance_total,
    }


def _ledger_cte():
    quote = connection.ops.quote_name
    entry_table = quote(KhataEntry._meta.db_table)
    payment_table = quote(Payment._meta.db_table)
    k = lambda field: quote(KhataEntry._meta.get_field(field).column)
    p = lambda field: quote(Payment._meta.get_field(field).column)
    return f"""
        WITH transactions AS (
            SELECT
                e.{k('id')}::text AS transaction_id,
                'PURCHASE'::text AS transaction_type,
                e.{k('entry_date')} AS transaction_date,
                e.{k('created_at')} AS created_at,
                COALESCE(NULLIF(e.{k('description')}, ''), 'Khata purchase') AS description,
                e.{k('total_amount')} AS debit_amount,
                0::numeric AS credit_amount,
                CASE WHEN e.{k('status')} = 'POSTED'
                    THEN e.{k('total_amount')} ELSE 0::numeric END AS balance_delta,
                e.{k('status')} AS status,
                NULL::text AS receipt_number,
                NULL::text AS payment_method,
                e.{k('entry_mode')}::text AS entry_mode
            FROM {entry_table} e
            WHERE e.{k('business')} = %s AND e.{k('customer')} = %s
            UNION ALL
            SELECT
                p.{p('id')}::text AS transaction_id,
                'PAYMENT'::text AS transaction_type,
                p.{p('payment_date')} AS transaction_date,
                p.{p('created_at')} AS created_at,
                COALESCE(
                    NULLIF(p.{p('notes')}, ''),
                    'Payment received (' || p.{p('payment_method')} || ')'
                ) AS description,
                0::numeric AS debit_amount,
                p.{p('amount')} AS credit_amount,
                CASE WHEN p.{p('status')} = 'POSTED'
                    THEN -p.{p('amount')} ELSE 0::numeric END AS balance_delta,
                p.{p('status')} AS status,
                p.{p('receipt_number')} AS receipt_number,
                p.{p('payment_method')} AS payment_method,
                NULL::text AS entry_mode
            FROM {payment_table} p
            WHERE p.{p('business')} = %s AND p.{p('customer')} = %s
        ), ledger AS (
            SELECT
                transactions.*,
                SUM(balance_delta) OVER (
                    ORDER BY transaction_date, created_at, transaction_type, transaction_id
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS running_balance
            FROM transactions
        )
    """


def get_customer_ledger_page(
    business,
    customer,
    *,
    start_date=None,
    end_date=None,
    transaction_type=None,
    page=1,
    page_size=20,
):
    conditions = []
    filter_params = []
    if start_date:
        conditions.append("transaction_date >= %s")
        filter_params.append(start_date)
    if end_date:
        conditions.append("transaction_date <= %s")
        filter_params.append(end_date)
    if transaction_type:
        conditions.append("transaction_type = %s")
        filter_params.append(transaction_type)
    where_sql = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    base_params = [business.pk, customer.pk, business.pk, customer.pk]

    with connection.cursor() as cursor:
        cursor.execute(
            _ledger_cte() + f"SELECT COUNT(*) FROM ledger{where_sql}",
            base_params + filter_params,
        )
        count = cursor.fetchone()[0]
        offset = (page - 1) * page_size
        cursor.execute(
            _ledger_cte()
            + f"""
                SELECT transaction_id, transaction_type, transaction_date, created_at,
                    description, debit_amount, credit_amount, status, receipt_number,
                    payment_method, entry_mode, running_balance
                FROM ledger{where_sql}
                ORDER BY transaction_date DESC, created_at DESC,
                    transaction_type DESC, transaction_id DESC
                LIMIT %s OFFSET %s
            """,
            base_params + filter_params + [page_size, offset],
        )
        columns = [column[0] for column in cursor.description]
        results = [dict(zip(columns, row)) for row in cursor.fetchall()]

    period_purchases = KhataEntry.objects.filter(
        business=business,
        customer=customer,
        status=KhataEntry.Status.POSTED,
    )
    period_payments = Payment.objects.filter(
        business=business,
        customer=customer,
        status=Payment.Status.POSTED,
    )
    if start_date:
        period_purchases = period_purchases.filter(entry_date__gte=start_date)
        period_payments = period_payments.filter(payment_date__gte=start_date)
    if end_date:
        period_purchases = period_purchases.filter(entry_date__lte=end_date)
        period_payments = period_payments.filter(payment_date__lte=end_date)
    purchase_total = _amount(period_purchases.aggregate(total=Sum("total_amount"))["total"])
    payment_total = _amount(period_payments.aggregate(total=Sum("amount"))["total"])
    opening_purchases = KhataEntry.objects.filter(
        business=business,
        customer=customer,
        status=KhataEntry.Status.POSTED,
    )
    opening_payments = Payment.objects.filter(
        business=business,
        customer=customer,
        status=Payment.Status.POSTED,
    )
    if start_date:
        opening_purchases = opening_purchases.filter(entry_date__lt=start_date)
        opening_payments = opening_payments.filter(payment_date__lt=start_date)
    else:
        opening_purchases = opening_purchases.none()
        opening_payments = opening_payments.none()
    opening_balance = (
        _amount(opening_purchases.aggregate(total=Sum("total_amount"))["total"])
        - _amount(opening_payments.aggregate(total=Sum("amount"))["total"])
    )
    closing_balance = opening_balance + purchase_total - payment_total
    return {
        "count": count,
        "page": page,
        "page_size": page_size,
        "results": results,
        "opening_balance": opening_balance,
        "period_purchases": purchase_total,
        "period_payments": payment_total,
        "closing_balance": closing_balance,
    }
