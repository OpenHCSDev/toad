"""The concrete compose controls used by shared delivery-failure declarations."""





from toad.native_style import StartsHidden


class ComposerPark(StartsHidden):
    """Hidden workspace slot holding detached pooled composers between tabs so closing a
    tab never unmounts or destroys a reusable composer subtree."""


