// WebAssembly: uma só tarefa (o navegador chama tudo da mesma thread); os trincos não fazem nada.
#pragma once
#include <stdint.h>
#define portMAX_DELAY 0xFFFFFFFFu
typedef void *TaskHandle_t;
typedef void *SemaphoreHandle_t;
typedef int BaseType_t;
