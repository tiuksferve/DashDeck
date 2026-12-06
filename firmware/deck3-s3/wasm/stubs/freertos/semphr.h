#pragma once
#include "FreeRTOS.h"
#define xSemaphoreCreateRecursiveMutex() ((SemaphoreHandle_t)1)
#define xSemaphoreTakeRecursive(m, t) (1)
#define xSemaphoreGiveRecursive(m) (1)
#define xSemaphoreGetMutexHolder(m) ((TaskHandle_t)0)
