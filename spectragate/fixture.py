from random import Random

from .documents import BUNDLE_VERSION

SHAPES = {'硅质': (.64, .75, .70, .49, .33, .28),
          '树脂': (.40, .48, .62, .75, .67, .51),
          '合金': (.58, .64, .67, .64, .60, .56)}


def example_bundle():
    rng = Random(2965)
    rows = []
    for split, size, start in (('train', 18, 0), ('calibration', 19, 180), ('trial', 12, 360)):
        for board, offset in (('棱镜台', 0), ('折镜台', 1)):
            for label, signature in SHAPES.items():
                for index in range(size):
                    identifier = f'micro-{len(rows) + 1:04d}'
                    acquired = start + index * 3 + offset
                    glare = rng.uniform(-.075, .075) + offset * .035
                    values = [round(base + glare + rng.gauss(0, .046 + offset * .016), 5) for base in signature]
                    rows.append(dict(id=identifier, specimen=identifier, instrument=board, label=label,
                                     split=split, acquired=acquired, revealed=acquired + rng.randint(4, 54),
                                     values=values))
    return dict(version=BUNDLE_VERSION, name='棱镜台与折镜台同批试料', bands=[460, 510, 560, 615, 680, 740], samples=rows)
