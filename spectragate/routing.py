def route(labels, supported):
    if not supported:
        return 'no_support', None
    if not labels:
        return 'empty', None
    if len(labels) == 1:
        return 'automatic', labels[0]
    return 'ambiguous', None
