"""Standard-library part generators.

Plain build123d functions in mm and degrees, also importable from sandboxed scripts. This package must not
import other Forge packages, because they don't exist inside the sandbox. ``GENERATORS`` lists what tools may
call by name; ``forge_mechanical.library`` adds units and validation.
"""

from forge_mechanical.stdlib._base import GENERATORS, Deg, Generator, Mm
from forge_mechanical.stdlib.everyday import (
    ball,
    cone,
    cylinder,
    gear_rack,
    handle,
    hook,
    knob,
    letters,
    name_plate,
    rounded_box,
    tray,
    wedge,
    wheel,
)
from forge_mechanical.stdlib.fasteners import blind_rivet, cap_screw, heat_set_insert, hex_nut, washer
from forge_mechanical.stdlib.motion import (
    belt_loop,
    gear_centre_distance,
    gear_mesh_angle,
    gt2_pulley,
    lead_screw,
    lead_screw_nut,
    linear_bearing,
    radial_bearing,
    shaft,
    shaft_coupler,
    spur_gear,
)
from forge_mechanical.stdlib.motors import hobby_servo, servo_horn, stepper_motor, tt_motor
from forge_mechanical.stdlib.structure import (
    bearing_block,
    box,
    extrusion,
    l_bracket,
    motor_mount_bracket,
    motor_mount_plate,
    plate,
    tube,
    u_bracket,
)
from forge_mechanical.stdlib.threads import big_nut, big_screw, jar, screw_lid

__all__ = [
    "GENERATORS",
    "Deg",
    "Generator",
    "Mm",
    "ball",
    "cone",
    "cylinder",
    "gear_rack",
    "handle",
    "hook",
    "knob",
    "letters",
    "name_plate",
    "rounded_box",
    "tray",
    "wedge",
    "wheel",
    "big_nut",
    "big_screw",
    "jar",
    "screw_lid",
    "bearing_block",
    "belt_loop",
    "blind_rivet",
    "heat_set_insert",
    "gear_mesh_angle",
    "box",
    "cap_screw",
    "extrusion",
    "gear_centre_distance",
    "gt2_pulley",
    "hex_nut",
    "hobby_servo",
    "l_bracket",
    "lead_screw",
    "lead_screw_nut",
    "linear_bearing",
    "motor_mount_bracket",
    "motor_mount_plate",
    "plate",
    "radial_bearing",
    "servo_horn",
    "shaft",
    "shaft_coupler",
    "spur_gear",
    "stepper_motor",
    "tt_motor",
    "tube",
    "u_bracket",
    "washer",
]
