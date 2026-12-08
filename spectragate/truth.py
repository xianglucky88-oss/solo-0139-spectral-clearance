def available_truth(rows, tick):
    return {row['id']: row['label'] for row in rows if row['revealed'] <= tick}
