idf_component_register(SRCS "tls_psk.cpp"
                       INCLUDE_DIRS "include"
                       REQUIRES esp_tls mqtt log)
