"""Descriptive enrichment never changes financial values or certified dates."""
from pathlib import Path


def display_identity(raw, observation):
    result = dict(raw)
    identity = observation.get('identity') if isinstance(observation, dict) else None
    if not isinstance(identity, dict):
        return result
    for field in ('title','sku','thumbnail_url'):
        if not result.get(field) and isinstance(identity.get(field), str):
            result[field] = identity[field]
            if field == 'sku' and identity[field]:
                result['sku_is_reference'] = identity.get('sku_is_reference') is not False
    if identity.get('status') == 'observed':
        for field in ('family_id','family_name','user_product_id','user_product_name'):
            if not result.get(field) and isinstance(identity.get(field), str):
                result[field] = identity[field]
    return result


def stock_script():
    return '<script>'+Path(__file__).with_name('listing_stock.js').read_text(encoding='utf-8')+'</script>'
