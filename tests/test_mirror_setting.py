"""Mirror is a setting now; switching it on anchors at the folders on screen."""


def test_turning_mirror_on_in_settings_anchors_at_the_pair_on_screen(real_tab, tmp_path):
    settings = real_tab._settings
    real_tab._remote.set_listing("/www/shop", [], at_root=False)
    assert not real_tab._mirror_local_base

    settings.mirror_navigation = True  # the window edits the same object
    real_tab.apply_settings(settings)
    assert real_tab._mirror_local_base == real_tab._local.path
    assert real_tab._mirror_remote_base == "/www/shop"

    settings.mirror_navigation = False
    real_tab.apply_settings(settings)
    assert real_tab._mirror_local_base == "" and real_tab._mirror_remote_base == ""


def test_with_mirror_on_entering_a_local_folder_lists_its_remote_twin(real_tab, monkeypatch):
    asked = []
    monkeypatch.setattr(real_tab, "_list_remote", asked.append)
    real_tab._remote.set_listing("/www/shop", [], at_root=False)
    real_tab._settings.mirror_navigation = True
    real_tab.apply_settings(real_tab._settings)
    real_tab._load_local(real_tab._local_child("assets"))
    assert asked == ["/www/shop/assets"]
