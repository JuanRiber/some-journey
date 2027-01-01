// O cliente de "Apagados recentemente": a lista e as duas voltas.
//
// O que se cobra aqui é o que as telas contam como certo: que a volta de uma
// memória ou de uma jornada chega a quem está mostrando dados (inclusive à tela
// da jornada, que não escuta as escritas comuns) e que o que voltou já abre
// sem esperar a rede.
//
// A API é falada por um cliente HTTP falso — sem rede, sem backend de pé.

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:some_journey/api.dart';
import 'package:some_journey/features/sync/seen.dart';
import 'package:some_journey/features/trash/trash_domain.dart';

Map<String, dynamic> _apagado(String kind, String id) => {
      'kind': kind,
      'id': id,
      'title': 'Item $id',
      'excerpt': null,
      'occurred_at': kind == 'memory' ? '2026-03-10T00:00:00Z' : null,
      'place_label': null,
      'status': kind == 'journey' ? 'paused' : null,
      'started_at': null,
      'ended_at': null,
      'image_url': null,
      'deleted_at': '2026-12-20T15:00:00Z',
      'purge_at': '2027-01-19T15:00:00Z',
    };

const _memoria = {
  'id': 'm1',
  'title': 'Praia',
  'text': 'Fim de tarde.',
  'latitude': -3.7,
  'longitude': -38.5,
  'occurred_at': '2026-03-10T00:00:00Z',
  'created_at': '2026-03-10T12:00:00Z',
  'images': <dynamic>[],
};

const _jornada = {
  'id': 'j1',
  'title': 'Litoral',
  'is_private': true,
  'status': 'paused',
  'created_at': '2026-03-01T12:00:00Z',
  'points_count': 2,
};

void main() {
  late http.Client original;
  final chamadas = <http.Request>[];

  setUp(() {
    chamadas.clear();
    Api.instance.debugSetToken('token-de-teste');
  });

  tearDown(() => Api.instance.swapClient(original));

  void responder(http.Response resposta) {
    original = Api.instance.swapClient(MockClient((req) async {
      chamadas.add(req);
      return resposta;
    }));
  }

  http.Response json(Object corpo, {int status = 200, String? proximo}) =>
      http.Response(
        jsonEncode(corpo),
        status,
        headers: {
          'content-type': 'application/json; charset=utf-8',
          'x-next-cursor': ?proximo,
        },
      );

  group('listTrash', () {
    test('lê memórias e jornadas da mesma lista, com o cursor', () async {
      responder(json(
        [_apagado('journey', 'j1'), _apagado('memory', 'm1')],
        proximo: 'CURSOR-A',
      ));

      final p = await Api.instance.listTrash();

      expect(chamadas.single.method, 'GET');
      expect(chamadas.single.url.path, endsWith('/trash'));
      expect(p.items.map((i) => i.kind), [TrashKind.journey, TrashKind.memory]);
      expect(p.items.first.status, 'paused');
      expect(p.nextCursor, 'CURSOR-A');
    });

    test('a página seguinte manda o cursor', () async {
      responder(json([_apagado('memory', 'm2')]));

      final p = await Api.instance.listTrash(cursor: 'CURSOR-A');

      expect(chamadas.single.url.queryParameters['cursor'], 'CURSOR-A');
      expect(p.hasMore, isFalse);
    });

    test('tipo desconhecido fica de fora sem derrubar a lista', () async {
      responder(json(
        [_apagado('life_phase', 'f1'), _apagado('memory', 'm1')],
        proximo: 'CURSOR-B',
      ));

      final p = await Api.instance.listTrash();

      expect(p.items.map((i) => i.id), ['m1']);
      // O cursor continua valendo: há mais páginas por trás do item pulado.
      expect(p.nextCursor, 'CURSOR-B');
    });
  });

  group('restoreMemory', () {
    test('chama a rota da memória e devolve a memória inteira', () async {
      responder(json(_memoria));

      final m = await Api.instance.restoreMemory('m1');

      expect(chamadas.single.method, 'POST');
      expect(chamadas.single.url.path, endsWith('/memories/m1/restore'));
      expect(m.title, 'Praia');
    });

    test('o que voltou já abre sem esperar a rede', () async {
      memoriasVistas.remove('m1');
      responder(json(_memoria));

      await Api.instance.restoreMemory('m1');

      expect(memoriasVistas['m1']?.title, 'Praia');
    });

    test('avisa as telas: as que escutam escritas e a da jornada', () async {
      responder(json(_memoria));
      final escritas = Api.instance.changes.value;
      final voltas = Api.instance.restores.value;

      await Api.instance.restoreMemory('m1');

      expect(Api.instance.changes.value, greaterThan(escritas));
      expect(Api.instance.restores.value, voltas + 1);
    });

    test('quando falha, ninguém é avisado de volta nenhuma', () async {
      responder(json({'detail': 'Memória não encontrada.'}, status: 404));
      final voltas = Api.instance.restores.value;

      await expectLater(
        Api.instance.restoreMemory('m1'),
        throwsA(isA<ApiError>()
            .having((e) => e.status, 'status', 404)
            .having((e) => e.message, 'message', 'Memória não encontrada.')),
      );
      expect(Api.instance.restores.value, voltas);
    });
  });

  group('restoreJourney', () {
    test('chama a rota da jornada e devolve o estado em que ela voltou', () async {
      responder(json(_jornada));

      final j = await Api.instance.restoreJourney('j1');

      expect(chamadas.single.method, 'POST');
      expect(chamadas.single.url.path, endsWith('/journeys/j1/restore'));
      expect(j.status, 'paused');
    });

    test('a estante já sabe dela, e as telas são avisadas', () async {
      capitulosVistos.remove('j1');
      responder(json(_jornada));
      final voltas = Api.instance.restores.value;

      await Api.instance.restoreJourney('j1');

      expect(capitulosVistos['j1']?.title, 'Litoral');
      expect(Api.instance.restores.value, voltas + 1);
    });
  });
}
