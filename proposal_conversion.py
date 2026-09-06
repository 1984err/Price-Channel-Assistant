"""Lossless normalization at the AI-to-executable-definition boundary."""
from copy import deepcopy


def normalize_conditions(value):
    if value is None:
        return ()
    if isinstance(value, dict):
        if not value:
            return ()
        if 'field' in value:
            value = [value]
        elif set(value) == {'all'} and isinstance(value['all'], list):
            value = value['all']
        elif all(isinstance(v, dict) and 'operator' in v and 'value' in v for v in value.values()):
            items = []
            for field, condition in value.items():
                if condition.get('field', field) != field:
                    raise ValueError('A condition names two different fields. Clarify it before freezing.')
                items.append(dict(condition, field=field))
            value = items
        else:
            raise ValueError('These conditions describe branches or prose rules, not executable comparisons. '
                             'Clarify upper/lower events separately; no conditions were discarded. '
                             'Use a list of field/operator/value objects.')
    if not isinstance(value, (list, tuple)) or any(not isinstance(c, dict) for c in value):
        raise ValueError('Conditions must be a list of field/operator/value objects.')
    for condition in value:
        if set(condition) != {'field', 'operator', 'value'}:
            raise ValueError('Each condition must contain exactly field, operator and value; extra rules cannot be silently ignored.')
    return tuple(deepcopy(value))
