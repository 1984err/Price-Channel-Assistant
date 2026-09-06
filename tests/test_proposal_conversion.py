import pytest
from proposal_conversion import normalize_conditions
from quant_workflow import validate_specification
from test_quant_workflow import specification


@pytest.mark.parametrize('value',[
    [{'field':'funding_rate','operator':'<','value':0}],
    {'field':'funding_rate','operator':'<','value':0},
    {'funding_rate':{'operator':'<','value':0}},
    {'all':[{'field':'funding_rate','operator':'<','value':0}]},
])
def test_supported_condition_shapes_preserve_meaning(value):
    assert normalize_conditions(value)==({'field':'funding_rate','operator':'<','value':0},)


@pytest.mark.parametrize('value',[
    {'upper_event':{'trade_side':'short'},'completed_candles_only':True},
    ['funding_rate'], {'funding_rate':{'field':'spread','operator':'<','value':0}},
    [{'field':'funding_rate','operator':'<','value':0,'optional':True}],
])
def test_unsupported_conditions_are_explained_not_dropped(value):
    with pytest.raises(ValueError): normalize_conditions(value)


def test_validator_does_not_crash_on_old_string_conditions():
    errors=validate_specification(specification(conditions=('upper_event','lower_event')))
    assert any('Conditions must' in e for e in errors)
