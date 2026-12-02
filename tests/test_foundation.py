from quantara import main


def test_quantara_package_imports() -> None:
    assert callable(main)
