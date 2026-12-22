import pytest
from forge_core.schemas import ProposalOption
from forge_physics.catalog import ACTUATORS, MECHANISMS, actuator_parts, mechanisms

# Everything the catalogs must offer.
MECHANISM_IDS = {
    "lead_screw", "ball_screw", "belt_linear", "rack_pinion", "crank_slider", "cam",
    "spur_gear", "planetary_gear", "worm_gear", "belt_reduction", "direct_drive",
}  # fmt: skip
ACTUATOR_IDS = {"dc_brushed", "bldc", "stepper", "hobby_servo", "smart_servo", "linear"}


def test_catalogs_are_complete():
    assert {m.id for m in MECHANISMS} == MECHANISM_IDS
    assert {a.id for a in ACTUATORS} == ACTUATOR_IDS
    for item in [*MECHANISMS, *ACTUATORS]:
        assert item.pros and item.cons and item.use_when and item.summary
    assert {m.conversion for m in mechanisms("rotary_to_linear")} == {"rotary_to_linear"}


@pytest.mark.parametrize("item", [*MECHANISMS, *ACTUATORS], ids=lambda i: i.id)
def test_profiles_fit_a_proposal_option(item):
    scores = item.profile.model_dump()
    assert ProposalOption(id=item.id, title=item.name, scores=scores).scores == scores


def test_self_locking_scores_agree_with_the_text():
    for m in MECHANISMS:
        if m.self_locking == "no":
            assert m.profile.self_locking <= 1, m.id
        else:
            assert m.profile.self_locking >= 4, m.id


def test_actuators_have_real_parts():
    assert "stepperonline-17hs19-2004s1" in {p.id for p in actuator_parts("stepper")}
    assert "towerpro-mg996r" in {p.id for p in actuator_parts("hobby_servo")}
    assert actuator_parts("dc_brushed")
