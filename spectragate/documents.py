from hashlib import sha256

from .codec import encode

BUNDLE_VERSION = 1
MODEL_VERSION = 1
CALIBRATION_VERSION = 1
RELEASE_VERSION = 1
PARTIAL_MODEL_VERSION = 1
MASK_REGISTRY_VERSION = 1
PARTIAL_CALIBRATION_VERSION = 1
PARTIAL_CASE_VERSION = 1
PARTIAL_RELEASE_VERSION = 1


def artifact_id(kind, payload):
    return f'{kind}-{sha256(encode(payload)).hexdigest()}'


def release_document(study_id, model_id, calibration_id, gate, model, calibration):
    return {'version': RELEASE_VERSION, 'study_id': study_id, 'model_id': model_id,
            'calibration_id': calibration_id, 'model': model, 'calibration': calibration,
            'qualification': gate}
