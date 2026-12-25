idf_component_register(SRCS "main.cpp" "station_a.cpp" "station_b.cpp"
                       INCLUDE_DIRS "."
                       REQUIRES common driver esp_driver_uart esp_driver_gpio
                                esp_wifi esp_netif esp_event nvs_flash cjson lwip
                                mqtt tls_psk)
