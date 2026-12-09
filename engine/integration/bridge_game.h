// Игровая часть моста: подключение к Python-режиссёру изнутри движка,
// снимки мира и исполнение команд.
//
// Отличие от bridge_net (транспорт) и engine_json (кадры): здесь единственное
// место, которое знает и про то, и про другое, и про реальный мир.
//
// Ключ запуска:  -bridge 127.0.0.1:8770   (host:port, путь /ws)
//
// Что делает:
//   1. после загрузки мира подключается и отправляет hello;
//   2. раз в 500 мс отправляет world_snapshot (игрок + ближние NPC);
//   3. читает кадры, исполняет команды, отвечает command_result;
//   4. `npc_say` печатает реплику как субтитр через Gothic::onPrint.
//
// Модель потоков: всё в главном потоке, из Gothic::tick. Транспорт
// неблокирующий (poll с нулевым таймаутом), поэтому кадр не тормозит игру.

#pragma once

#include <string_view>

namespace GothicAi {

// Разбирает -bridge из командной строки. Без ключа мост выключен.
void bridgeInitFromCommandLine();

// Вызывается из Gothic::onWorldLoaded: подключение и первый снимок.
void bridgeOnWorldLoaded();

// Вызывается каждый кадр из Gothic::tick.
void bridgeOnTick();

bool bridgeConnected();

// Адрес моста, как разобран из командной строки (для лога и тестов).
std::string_view bridgeAddress();

} // namespace GothicAi
