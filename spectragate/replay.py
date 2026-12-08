from .assessment import trial_predictions
from .clock import MAX_TICK
from .metrics import by_instrument, summarize
from .truth import available_truth
from .validation import integer


def replay(bundle, model, calibration, tick):
    tick = integer(tick, '回放截点', 0, MAX_TICK)
    rows, predictions = trial_predictions(bundle, model, calibration)
    issued = [item for item in predictions if item['acquired'] <= tick]
    labels = available_truth(rows, tick)
    return dict(tick=tick, issued=len(issued), pending_truth=len(issued) - len(labels),
                overall=summarize(issued, labels), instruments=by_instrument(issued, labels), samples=[
                    {**item, 'truth': labels.get(item['id'])} for item in issued
                ])
