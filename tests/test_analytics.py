from analytics.financial import overview, anomaly_explanations

def test_overview_is_deterministic():
    rows=[{'date':'2026-09-01','description':'Salary','amount':50000,'type':'credit','category':'Income'}, {'date':'2026-09-02','description':'Food','amount':500,'type':'debit','category':'Food & Dining'}]
    result=overview(rows,current_balance=10000)
    assert result['monthly_income']==50000
    assert result['monthly_spending']==500
    assert result['savings_rate']==99.0

def test_anomaly_explanation_returns_reasons():
    rows=[]
    for i,a in enumerate([100,110,90,5000]):rows.append({'date':f'2026-09-{i+1:02d}','description':f'M{i}','amount':a,'type':'debit','category':'Other','merchant':f'M{i}'})
    result=anomaly_explanations(rows)
    assert any(x['amount']==5000 for x in result)
    assert not any(x['amount']==100 for x in result)


def test_forecast_compare_holdout_and_short_series():
    from analytics.forecast import compare

    short = [{'date': '2026-01-05', 'description': 'A', 'amount': -100, 'type': 'debit'}]
    assert compare(short)['holdout_evaluated'] is False

    four_months = [
        {'date': f'2026-0{m}-05', 'description': 'A', 'amount': -100 * m, 'type': 'debit'}
        for m in range(1, 5)
    ]
    res = compare(four_months)
    assert res['holdout_evaluated'] is True
    assert res['selected'] in {'naive', 'moving_average', 'weighted_moving_average', 'holt_smoothing'}
