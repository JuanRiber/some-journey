// "Desfazer": o aviso que aparece logo depois de apagar.
//
// Apagar uma memória ou uma jornada tira a pessoa da tela — o detalhe de algo
// apagado não tem o que mostrar. O aviso com "Desfazer" precisa então aparecer
// na tela que ficou POR BAIXO, e o toque nele acontece quando a tela que apagou
// já não existe. É isso que estes testes seguram: o aviso sobrevive à saída, a
// volta acontece, e quem está olhando o roteiro de uma jornada vê a parada
// voltar — mesmo sendo a única tela que não escuta as escritas comuns.
//
// A API é falada por um cliente HTTP falso — sem rede, sem backend de pé.

import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:some_journey/api.dart';
import 'package:some_journey/design/theme.dart';
import 'package:some_journey/design/tokens.dart';
import 'package:some_journey/features/trash/restore.dart';
import 'package:some_journey/features/trash/trash_domain.dart';
import 'package:some_journey/screens/journey_detail.dart';
import 'package:some_journey/screens/memory_detail.dart';

Map<String, dynamic> _memoria(String id, {String titulo = 'Praia de Iracema'}) => {
      'id': id,
      'title': titulo,
      'text': 'O fim de tarde daqui.',
      'latitude': -3.72,
      'longitude': -38.51,
      'occurred_at': '2026-08-28T21:30:00Z',
      'created_at': '2026-08-28T21:30:00Z',
      'images': <dynamic>[],
      'music': <dynamic>[],
      'image_url': null,
      'place_label': 'Fortaleza',
    };

Map<String, dynamic> _ponto(String id, int posicao) => {
      'memory_id': id,
      'position': posicao,
      'title': 'Parada $id',
      'text': '',
      'latitude': -3.72,
      'longitude': -38.51,
      'occurred_at': '2026-08-2${posicao}T12:00:00Z',
      'created_at': '2026-08-2${posicao}T12:00:00Z',
      'place_label': 'Fortaleza',
    };

Map<String, dynamic> _jornada({
  String status = 'finished',
  List<Map<String, dynamic>> pontos = const [],
}) =>
    {
      'id': 'j1',
      'title': 'Litoral',
      'description': null,
      'mood': null,
      'is_private': true,
      'cover_image_url': null,
      'status': status,
      'started_at': '2026-08-20T12:00:00Z',
      'ended_at': status == 'finished' ? '2026-08-30T12:00:00Z' : null,
      'created_at': '2026-08-20T12:00:00Z',
      'points_count': pontos.length,
      'points': pontos,
      'route': null,
    };

http.Response _json(Object corpo, [int status = 200]) =>
    http.Response.bytes(utf8.encode(jsonEncode(corpo)), status,
        headers: {'content-type': 'application/json; charset=utf-8'});

/// Luminância relativa e contraste da WCAG 2.1 — a mesma conta de
/// `contrast_test.dart`.
double _luminancia(Color c) {
  double canal(double v) =>
      v <= 0.03928 ? v / 12.92 : math.pow((v + 0.055) / 1.055, 2.4).toDouble();
  return 0.2126 * canal(c.r) + 0.7152 * canal(c.g) + 0.0722 * canal(c.b);
}

double _contraste(Color a, Color b) {
  final la = _luminancia(a);
  final lb = _luminancia(b);
  return (math.max(la, lb) + 0.05) / (math.min(la, lb) + 0.05);
}

void main() {
  late http.Client anterior;

  /// Cada pedido que SAIU, na ordem.
  late List<http.Request> pedidos;

  /// A jornada como o servidor a tem agora.
  late Map<String, dynamic> jornada;

  /// O que o servidor responde a cada "restaurar" (por caminho). Sem entrada,
  /// responde como uma API que ainda não tem a rota.
  late Map<String, http.Response Function()> voltas;

  /// Resposta forçada para um DELETE, quando o teste quer que apagar falhe.
  http.Response? aoApagar;
  var sessao = 0;

  setUp(() {
    SharedPreferences.setMockInitialValues(<String, Object>{});
    pedidos = [];
    jornada = _jornada();
    voltas = {};
    aoApagar = null;
    // Uma sessão por teste: o que um teste leu não fica na mão do seguinte.
    Api.instance.debugSetToken('desfazer-${sessao++}');
    anterior = Api.instance.swapClient(MockClient((r) async {
      pedidos.add(r);
      final caminho = r.url.path;
      if (r.method == 'DELETE') return aoApagar ?? http.Response('', 204);
      if (r.method == 'POST' && caminho.endsWith('/restore')) {
        return voltas[caminho]?.call() ?? _json({'detail': 'Not Found'}, 404);
      }
      if (r.method == 'PATCH') return _json(_memoria(caminho.split('/').last));
      if (caminho.endsWith('/map')) {
        return _json({'journey': jornada, 'tracks': <String, dynamic>{}, 'distance_m': 0});
      }
      if (caminho.endsWith('/tracks')) return _json(<dynamic>[]);
      if (caminho.endsWith('/memories')) return _json(<dynamic>[]);
      if (caminho.startsWith('/memories/')) {
        return _json(_memoria(caminho.split('/').last));
      }
      return _json(jornada);
    }));
  });

  tearDown(() {
    Api.instance.swapClient(anterior);
    Api.instance.debugSetToken(null);
  });

  Iterable<String> saidos(String metodo) =>
      pedidos.where((r) => r.method == metodo).map((r) => r.url.path);

  int leiturasDaJornada() => pedidos
      .where((r) => r.method == 'GET' && r.url.path == '/journeys/j1')
      .length;

  /// Sobe uma tela de entrada e, por cima dela, [tela] — como no app, onde o
  /// detalhe é sempre aberto a partir de outra tela, e é para ela que se volta.
  ///
  /// A superfície é ALTA de propósito: o detalhe é uma lista preguiçosa, e o
  /// que se apaga fica no fim dela.
  Future<void> abrirPorCima(
    WidgetTester tester,
    Widget tela, {
    Size tamanho = const Size(390, 2800),
  }) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = tamanho;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(MaterialApp(
      // O tema do app, e não o do Material: é ele que decide o tamanho dos
      // botões, e foi por montar a tela sem ele que a confirmação sem botões
      // passou despercebida.
      theme: buildSjTheme(sjLight),
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: TextButton(
              onPressed: () => Navigator.of(context).push(
                MaterialPageRoute<void>(builder: (_) => tela),
              ),
              child: const Text('ENTRADA'),
            ),
          ),
        ),
      ),
      onGenerateRoute: (s) => MaterialPageRoute<void>(
        settings: s,
        builder: (context) => Scaffold(
          body: Column(
            children: [
              Text('ROTA ${s.name} ${s.arguments}'),
              // A "tela da memória" dos testes da jornada: apaga e volta, ou
              // só volta.
              TextButton(
                onPressed: () async {
                  await Api.instance.deleteMemory('${s.arguments}');
                  if (context.mounted) Navigator.of(context).pop();
                },
                child: const Text('APAGAR E VOLTAR'),
              ),
              TextButton(
                onPressed: () => Navigator.of(context).pop(),
                child: const Text('SÓ VOLTAR'),
              ),
            ],
          ),
        ),
      ),
    ));
    await tester.tap(find.text('ENTRADA'));
    await tester.pumpAndSettle();
  }

  Future<void> apagarMemoria(WidgetTester tester) async {
    await tester.ensureVisible(find.text('Apagar memória'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Apagar memória'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('SIM, APAGAR'));
    await tester.pumpAndSettle();
  }

  Future<void> excluirJornada(WidgetTester tester) async {
    await tester.ensureVisible(find.text('Excluir jornada'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Excluir jornada'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('SIM, EXCLUIR'));
    await tester.pumpAndSettle();
  }

  group('depois de apagar uma memória', () {
    testWidgets('o aviso aparece na tela que ficou, com Desfazer',
        (tester) async {
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));

      await apagarMemoria(tester);

      expect(saidos('DELETE'), ['/memories/m1']);
      expect(find.byType(MemoryDetailScreen), findsNothing);
      expect(find.text('ENTRADA'), findsOneWidget);
      expect(find.text('Memória apagada.'), findsOneWidget);
      expect(find.widgetWithText(SnackBarAction, 'Desfazer'), findsOneWidget);
    });

    testWidgets('Desfazer traz de volta e diz que voltou', (tester) async {
      voltas['/memories/m1/restore'] = () => _json(_memoria('m1'));
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await apagarMemoria(tester);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(saidos('POST'), ['/memories/m1/restore']);
      expect(find.text('Memória restaurada.'), findsOneWidget);
      expect(find.text('Memória apagada.'), findsNothing);
    });

    testWidgets('a confirmação de apagar mostra os dois botões, dentro da tela',
        (tester) async {
      // O tema pede largura cheia para o botão primário. Numa linha com dois
      // botões isso vira largura infinita: em release o botão não era
      // desenhado, e sobrava a pergunta sem ter onde responder.
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await tester.ensureVisible(find.text('Apagar memória'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Apagar memória'));
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      final tela = tester.getRect(find.byType(MemoryDetailScreen));
      for (final rotulo in ['SIM, APAGAR', 'Cancelar']) {
        final botao = tester.getRect(find.text(rotulo));
        expect(botao.left >= tela.left && botao.right <= tela.right, isTrue,
            reason: '"$rotulo" cabe na largura da tela ($botao em $tela)');
      }
    });

    testWidgets('com espaço, os dois botões da confirmação ficam lado a lado',
        (tester) async {
      // O botão de apagar é do tamanho do rótulo — não uma faixa de lado a
      // lado com o "Cancelar" empurrado para baixo.
      await abrirPorCima(
        tester,
        const MemoryDetailScreen(memoryId: 'm1'),
        tamanho: const Size(700, 2800),
      );
      await tester.ensureVisible(find.text('Apagar memória'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Apagar memória'));
      await tester.pumpAndSettle();

      final sim = tester.getRect(find.text('SIM, APAGAR'));
      final nao = tester.getRect(find.text('Cancelar'));
      expect(sim.center.dy, moreOrLessEquals(nao.center.dy, epsilon: 1));
      expect(sim.right, lessThan(nao.left));
    });

    testWidgets('o aviso espera o bastante para ser lido, e depois some',
        (tester) async {
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await apagarMemoria(tester);

      // Quatro segundos é o padrão do Material. Aos seis ele ainda está na
      // tela — inteiro, e não só terminando de sair: o segundo pump dá tempo
      // de a animação de saída acabar, se ela tivesse começado.
      await tester.pump(const Duration(seconds: 5));
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();
      expect(find.text('Desfazer'), findsOneWidget);

      await tester.pump(const Duration(seconds: 3));
      await tester.pumpAndSettle();
      expect(find.text('Desfazer'), findsNothing);
      expect(saidos('POST'), isEmpty, reason: 'sumir não restaura nada');
    });

    testWidgets('sem conexão na volta: diz onde ainda dá para restaurar',
        (tester) async {
      voltas['/memories/m1/restore'] = () => throw Exception('sem rede');
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await apagarMemoria(tester);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(find.text('Memória restaurada.'), findsNothing);
      expect(
        find.textContaining('Configurações › Apagados recentemente'),
        findsOneWidget,
      );
    });

    testWidgets('resposta que o app não entende na volta: diz que não deu '
        'para saber, e onde conferir', (tester) async {
      // Um 200 que não é o JSON esperado (a página de um proxy, uma API mais
      // nova). Antes, o aviso sumia com o toque e nada era dito.
      voltas['/memories/m1/restore'] =
          () => http.Response('<html>manutenção</html>', 200);
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await apagarMemoria(tester);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      expect(
        find.text('Não deu para saber se voltou: o servidor respondeu de um '
            'jeito que este app não entende. Dá para tentar de novo em '
            'Configurações › Apagados recentemente.'),
        findsOneWidget,
      );
    });

    testWidgets('servidor que ainda não conhece a rota: explica, sem "Not Found"',
        (tester) async {
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));
      await apagarMemoria(tester);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(find.textContaining('Not Found'), findsNothing);
      expect(find.textContaining('o servidor precisa ser atualizado'), findsOneWidget);
    });

    testWidgets('se apagar falha, nada é anunciado como apagado',
        (tester) async {
      aoApagar = _json({'detail': 'Erro interno.'}, 500);
      await abrirPorCima(tester, const MemoryDetailScreen(memoryId: 'm1'));

      await apagarMemoria(tester);

      expect(find.byType(MemoryDetailScreen), findsOneWidget);
      expect(find.text('Memória apagada.'), findsNothing);
      expect(find.text('Desfazer'), findsNothing);
    });
  });

  group('depois de excluir uma jornada', () {
    testWidgets('o aviso aparece na tela que ficou, e Desfazer a traz de volta',
        (tester) async {
      voltas['/journeys/j1/restore'] = () => _json(_jornada());
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));

      await excluirJornada(tester);

      expect(saidos('DELETE'), ['/journeys/j1']);
      expect(find.byType(JourneyDetailScreen), findsNothing);
      expect(find.text('Jornada excluída.'), findsOneWidget);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(saidos('POST'), ['/journeys/j1/restore']);
      expect(find.text('Jornada restaurada.'), findsOneWidget);
    });

    testWidgets('a que estava em curso e volta em pausa: o aviso diz por quê',
        (tester) async {
      jornada = _jornada(status: 'active');
      voltas['/journeys/j1/restore'] = () => _json(_jornada(status: 'paused'));
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));
      await excluirJornada(tester);

      await tester.tap(find.text('Desfazer'));
      await tester.pumpAndSettle();

      expect(
        find.text('Jornada restaurada em pausa: outra jornada está em curso.'),
        findsOneWidget,
      );
    });
  });

  group('a jornada por baixo', () {
    setUp(() => jornada = _jornada(pontos: [_ponto('a', 1), _ponto('b', 2)]));

    testWidgets('memória apagada de dentro dela: o roteiro relê na volta',
        (tester) async {
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));
      final antes = leiturasDaJornada();

      await tester.tap(find.text('Parada a').first);
      await tester.pumpAndSettle();
      expect(find.text('ROTA /memory a'), findsOneWidget);
      await tester.tap(find.text('APAGAR E VOLTAR'));
      await tester.pumpAndSettle();

      expect(leiturasDaJornada(), antes + 1,
          reason: 'a parada apagada não pode continuar no roteiro');
    });

    testWidgets('só olhar a memória e voltar não custa uma releitura',
        (tester) async {
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));
      final antes = leiturasDaJornada();

      await tester.tap(find.text('Parada a').first);
      await tester.pumpAndSettle();
      await tester.tap(find.text('SÓ VOLTAR'));
      await tester.pumpAndSettle();

      expect(leiturasDaJornada(), antes);
    });

    testWidgets('uma memória restaurada volta ao roteiro que está na tela',
        (tester) async {
      voltas['/memories/a/restore'] = () => _json(_memoria('a'));
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));
      final antes = leiturasDaJornada();

      await Api.instance.restoreMemory('a');
      await tester.pumpAndSettle();

      expect(leiturasDaJornada(), antes + 1);
    });

    testWidgets('uma escrita comum não faz a tela da jornada reler',
        (tester) async {
      // É o que o gravador de percurso faz a cada lote de GPS. Se a tela
      // relesse a cada escrita, releria a página inteira a cada vinte segundos.
      await abrirPorCima(tester, const JourneyDetailScreen(journeyId: 'j1'));
      final antes = leiturasDaJornada();

      await Api.instance.updateMemory('zz', {'title': 'outro'});
      await tester.pumpAndSettle();

      expect(leiturasDaJornada(), antes);
    });
  });

  group('o aviso em si', () {
    for (final (modo, esquema) in [('claro', sjLight), ('escuro', sjDark)]) {
      testWidgets('no $modo, "Desfazer" se lê sobre o fundo do aviso',
          (tester) async {
        late ScaffoldMessengerState avisos;
        await tester.pumpWidget(MaterialApp(
          theme: buildSjTheme(esquema),
          home: Builder(builder: (context) {
            avisos = ScaffoldMessenger.of(context);
            return const Scaffold(body: SizedBox.expand());
          }),
        ));

        showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
        await tester.pumpAndSettle();

        final fundo = tester
            .widget<Material>(find
                .descendant(
                    of: find.byType(SnackBar), matching: find.byType(Material))
                .first)
            .color!;
        final rotulo = tester.widget<RichText>(find.descendant(
          of: find.byType(SnackBarAction),
          matching: find.byType(RichText),
        ));
        final tinta = rotulo.text.style!.color!;

        expect(_contraste(tinta, fundo), greaterThanOrEqualTo(4.5),
            reason: 'o rótulo de uma ação é corpo, não ornamento');
      });
    }

    testWidgets('com leitor de tela, o aviso espera a pessoa', (tester) async {
      // Quem navega por voz não alcança um botão em oito segundos.
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          const FakeAccessibilityFeatures(accessibleNavigation: true);
      addTearDown(tester.platformDispatcher.clearAccessibilityFeaturesTestValue);
      late ScaffoldMessengerState avisos;
      await tester.pumpWidget(MaterialApp(
        home: Builder(builder: (context) {
          avisos = ScaffoldMessenger.of(context);
          return const Scaffold(body: SizedBox.expand());
        }),
      ));

      showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
      await tester.pumpAndSettle();
      await tester.pump(const Duration(seconds: 30));
      await tester.pumpAndSettle();

      expect(find.text('Desfazer'), findsOneWidget);
    });

    testWidgets('com leitor de tela, o aviso que espera pode ser fechado '
        'sem desfazer', (tester) async {
      // Um aviso que não some sozinho precisa de uma saída que não seja
      // "Desfazer". Sem ela ele ficava na tela pelo resto da sessão — e os
      // avisos seguintes, de qualquer tela, presos na fila atrás dele.
      tester.platformDispatcher.accessibilityFeaturesTestValue =
          const FakeAccessibilityFeatures(accessibleNavigation: true);
      addTearDown(tester.platformDispatcher.clearAccessibilityFeaturesTestValue);
      late ScaffoldMessengerState avisos;
      await tester.pumpWidget(MaterialApp(
        theme: buildSjTheme(sjLight),
        home: Builder(builder: (context) {
          avisos = ScaffoldMessenger.of(context);
          return const Scaffold(body: SizedBox.expand());
        }),
      ));
      showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
      await tester.pumpAndSettle();

      await tester.tap(find.byTooltip('Fechar aviso'));
      await tester.pumpAndSettle();

      expect(find.text('Memória apagada.'), findsNothing);
      expect(saidos('POST'), isEmpty, reason: 'fechar não desfaz');

      avisos.showSnackBar(const SnackBar(content: Text('OUTRO AVISO')));
      await tester.pumpAndSettle();
      expect(find.text('OUTRO AVISO'), findsOneWidget);
    });

    for (final (modo, esquema) in [('claro', sjLight), ('escuro', sjDark)]) {
      testWidgets('no $modo, o botão de fechar se vê sobre o fundo do aviso',
          (tester) async {
        tester.platformDispatcher.accessibilityFeaturesTestValue =
            const FakeAccessibilityFeatures(accessibleNavigation: true);
        addTearDown(
            tester.platformDispatcher.clearAccessibilityFeaturesTestValue);
        late ScaffoldMessengerState avisos;
        await tester.pumpWidget(MaterialApp(
          theme: buildSjTheme(esquema),
          home: Builder(builder: (context) {
            avisos = ScaffoldMessenger.of(context);
            return const Scaffold(body: SizedBox.expand());
          }),
        ));
        showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
        await tester.pumpAndSettle();

        final fundo = tester
            .widget<Material>(find
                .descendant(
                    of: find.byType(SnackBar), matching: find.byType(Material))
                .first)
            .color!;
        final icone = find.descendant(
          of: find.byType(SnackBar),
          matching: find.byIcon(Icons.close),
        );
        final tinta = IconTheme.of(tester.element(icone)).color!;

        expect(_contraste(tinta, fundo), greaterThanOrEqualTo(4.5));
        // E o alvo do toque é de dedo, não de ponteiro.
        final alvo = tester.getSize(find.descendant(
          of: find.byType(SnackBar),
          matching: find.byType(IconButton),
        ));
        expect(alvo.shortestSide, greaterThanOrEqualTo(44));
      });
    }

    testWidgets('sem leitor de tela o aviso some sozinho, e não leva botão '
        'de fechar', (tester) async {
      late ScaffoldMessengerState avisos;
      await tester.pumpWidget(MaterialApp(
        theme: buildSjTheme(sjLight),
        home: Builder(builder: (context) {
          avisos = ScaffoldMessenger.of(context);
          return const Scaffold(body: SizedBox.expand());
        }),
      ));

      showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
      await tester.pumpAndSettle();

      expect(find.text('Desfazer'), findsOneWidget);
      expect(find.byTooltip('Fechar aviso'), findsNothing);
    });

    testWidgets('apagar duas coisas seguidas: vale o aviso da última',
        (tester) async {
      late ScaffoldMessengerState avisos;
      await tester.pumpWidget(MaterialApp(
        home: Builder(builder: (context) {
          avisos = ScaffoldMessenger.of(context);
          return const Scaffold(body: SizedBox.expand());
        }),
      ));

      showDeletedNotice(avisos, kind: TrashKind.memory, id: 'm1');
      await tester.pumpAndSettle();
      showDeletedNotice(avisos, kind: TrashKind.journey, id: 'j1');
      await tester.pumpAndSettle();

      expect(find.text('Memória apagada.'), findsNothing);
      expect(find.text('Jornada excluída.'), findsOneWidget);
    });
  });
}
