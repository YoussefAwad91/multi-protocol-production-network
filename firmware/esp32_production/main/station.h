// station.h - the two station personalities in the production firmware.
// NVS station/role selects A or B; station/transport selects ESP32 B's production link.
#pragma once

extern "C" void station_a_start(void);  // USB-serial production station (legacy ESP32 A behaviour)
extern "C" void station_b_start(void);  // Wi-Fi inspection station (legacy ESP32 B behaviour)
