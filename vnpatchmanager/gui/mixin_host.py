"""Type-only Tk host so mixins can see window attributes without a runtime base."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any
    from tkinter import Misc

    class MixinHost(Misc):
        """VNPatchManagerApp surface used by the GUI mixins during type checking."""

        def __getattr__(self, name: str) -> Any: ...

        def __setattr__(self, name: str, value: Any) -> None: ...

else:

    class MixinHost:
        """Empty runtime base. CTk is mixed in on VNPatchManagerApp."""
