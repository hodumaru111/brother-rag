from brag.models import TARGET_MODELS, extract_models, in_scope_codes


def test_ten_models():
    assert len(TARGET_MODELS) == 10


def test_variants_normalize():
    assert in_scope_codes("MFC-L2805DW에서 오류") == ["MFC-L2805DW"]
    assert in_scope_codes("dcp t830dw랑 T835 차이") == ["DCP-T830DW", "DCP-T835DW"]
    assert in_scope_codes("L2885 토너") == ["MFC-L2885DW"]


def test_bare_number_ignored():
    assert in_scope_codes("830페이지 참고") == []


def test_out_of_scope_detected():
    ms = extract_models("DCP-T430W 설정")
    assert len(ms) == 1 and not ms[0].in_scope
