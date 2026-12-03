#pragma once
#include <stdbool.h>
#include <stdint.h>

enum { KEY_HOME_INDEX = 2, KEY_OK_INDEX = 4, KEY_AIM_INDEX = 6, KEY_MODE_INDEX = 8 };

typedef struct {
    uint16_t forward;
    bool aim, sensitivity, calibrate;
} ButtonActions;

/* AIM is a modifier: hold it first, then tap a function key. After a chord,
 * release all keys before pointing again. MODE fires on release so a
 * MODE-first setup chord cannot also toggle mute. */
static inline ButtonActions buttonActions(uint16_t previous, uint16_t held, bool *chord)
{
    const uint16_t aim = 1u << KEY_AIM_INDEX;
    const uint16_t mode = 1u << KEY_MODE_INDEX;
    const uint16_t others = held & ~aim;
    const uint16_t rising = held & ~previous;
    ButtonActions a = {0};
    if (held & aim) {
        if (others) *chord = true;
        a.aim = !*chord;
        a.sensitivity = others == (1u << KEY_OK_INDEX) && (rising & others);
        a.calibrate = others == (1u << KEY_HOME_INDEX) && (rising & others);
    } else if (!*chord) {
        a.forward = (rising & ~mode) | (previous & ~held & mode);
    }
    if (!held) *chord = false;
    return a;
}
