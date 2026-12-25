idf_component_register(SRCS "main.cpp" "bench_responder.cpp"
                       INCLUDE_DIRS "."
                       REQUIRES common tls_psk esp_wifi esp_netif esp_event nvs_flash mqtt lwip esp_driver_uart)
