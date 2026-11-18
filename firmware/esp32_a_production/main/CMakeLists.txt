idf_component_register(SRCS "main.cpp"
                       INCLUDE_DIRS "."
                       REQUIRES common driver esp_driver_gpio esp_driver_uart cjson)
