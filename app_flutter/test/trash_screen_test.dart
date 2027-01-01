// A tela "Apagados recentemente" (Configurações › Backup e dados).
//
// O app guarda por 30 dias o que a pessoa apaga, "para o toque errado ter
// volta" — e durante meses não houve tela para voltar: só mexendo no banco.
// Estes testes seguram a volta inteira: a pessoa reconhece o que apagou, sabe
// quanto tempo tem, restaura com um toque e fica sabendo o que aconteceu —
// inclusive quando não dá certo, e inclusive quando o servidor publicado ainda
// não conhece a rota.
//
// A API é falada por um cliente HTTP falso — sem rede, sem backend de pé.

import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:some_journey/api.dart';
import 'package:some_journey/design/components.dart';
import 'package:some_journey/design/theme.dart';
import 'package:some_journey/design/theme_controller.dart';
import 'package:some_journey/design/tokens.dart';
import 'package:some_journey/features/phases/phase_store.dart';
import 'package:some_journey/main.dart';
import 'package:some_journey/screens/settings.dart';
import 'package:some_journey/screens/trash.dart';
import 'package:some_journey/widgets/sj_image.dart';

/// O "agora" da tela nos testes: meio-dia UTC, o mesmo dia do calendário em
/// qualquer fuso entre -11 e +11.
final _agora = DateTime.parse('2027-01-07T12:00:00Z');

/// O prazo de uma linha, lido como frase: na tela, os espaços de "em N dias"
/// são dos que não se partem.
Finder _prazo(String frase) => find.byWidgetPredicate(
      (w) => w is Text && w.data?.replaceAll('\u00A0', ' ') == frase,
    );

Map<String, dynamic> _apagado(
  String kind,
  String id, {
  String title = '',
  String? excerpt,
  String? placeLabel,
  String? status,
  String? startedAt,
  String? imageUrl,
  int somEm = 12,
}) =>
    {
      'kind': kind,
      'id': id,
      'title': title,
      'excerpt': excerpt,
      'occurred_at': kind == 'memory' ? '2026-03-10T00:00:00Z' : null,
      'place_label': placeLabel,
      'status': status,
      'started_at': startedAt,
      'ended_at': null,
      'image_url': imageUrl,
      'deleted_at':
          _agora.subtract(Duration(days: 30 - somEm)).toIso8601String(),
      'purge_at': _agora.add(Duration(days: somEm)).toIso8601String(),
    };

const _memoriaDeVolta = {
  'id': 'm1',
  'title': 'Show',
  'text': 'Primeira fila.',
  'latitude': -3.7,
  'longitude': -38.5,
  'occurred_at': '2026-03-10T00:00:00Z',
  'created_at': '2026-03-10T12:00:00Z',
  'images': <dynamic>[],
};

Map<String, dynamic> _jornadaDeVolta(String status) => {
      'id': 'j1',
      'title': 'Chapada',
      'is_private': true,
      'status': status,
      'created_at': '2026-03-01T12:00:00Z',
      'points_count': 2,
    };

http.Response _json(Object corpo, {int status = 200, String? proximo}) =>
    http.Response.bytes(
      utf8.encode(jsonEncode(corpo)),
      status,
      headers: {
        'content-type': 'application/json; charset=utf-8',
        'x-next-cursor': ?proximo,
      },
    );

void main() {
  late http.Client anterior;

  /// Cada pedido que SAIU, na ordem.
  late List<http.Request> pedidos;

  /// O que o servidor responde à lista, por cursor ('' = primeira página).
  late Map<String, http.Response Function()> paginas;

  /// O que o servidor responde a um "restaurar", por caminho.
  late Map<String, http.Response Function()> voltas;
  var sessao = 0;

  setUp(() {
    // Um 401 faz o cliente conferir a sessão guardada antes de desistir dela;
    // sem um cofre de mentira essa leitura nunca responde.
    SharedPreferences.setMockInitialValues(<String, Object>{});
    pedidos = [];
    paginas = {'': () => _json(<dynamic>[])};
    voltas = {};
    Api.instance.debugSetToken('apagados-${sessao++}');
    anterior = Api.instance.swapClient(MockClient((r) async {
      pedidos.add(r);
      if (r.method == 'GET' && r.url.path.endsWith('/trash')) {
        return paginas[r.url.queryParameters['cursor'] ?? '']!();
      }
      final volta = voltas[r.url.path];
      if (r.method == 'POST' && volta != null) return volta();
      return _json({'detail': 'Not Found'}, status: 404);
    }));
  });

  tearDown(() {
    Api.instance.swapClient(anterior);
    Api.instance.debugSetToken(null);
  });

  Future<void> abrir(WidgetTester tester,
      {Size tamanho = const Size(390, 1800)}) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = tamanho;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(MaterialApp(
      // Com o tema do app: é ele que dá tamanho e cor aos componentes.
      theme: buildSjTheme(sjLight),
      home: TrashScreen(now: () => _agora),
      onGenerateRoute: (s) => MaterialPageRoute<void>(
        settings: s,
        builder: (_) => Scaffold(body: Text('ROTA ${s.name}')),
      ),
    ));
    // Sem `pumpAndSettle`: com mais páginas por vir, o rodapé gira para sempre.
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
  }

  Iterable<String> saidos(String metodo) =>
      pedidos.where((r) => r.method == metodo).map((r) => r.url.path);

  /// As páginas da lista que foram pedidas, pelo cursor ('' = a primeira).
  List<String> cursores() => [
        for (final r in pedidos)
          if (r.method == 'GET' && r.url.path.endsWith('/trash'))
            r.url.queryParameters['cursor'] ?? '',
      ];

  group('a lista', () {
    testWidgets('cada item diz o que é, de quando e quanto tempo ainda tem',
        (tester) async {
      paginas[''] = () => _json([
            _apagado('journey', 'j1',
                title: 'Chapada',
                excerpt: 'Sete dias de trilha.',
                status: 'paused',
                startedAt: '2026-03-01T00:00:00Z',
                somEm: 30),
            _apagado('memory', 'm1',
                title: 'Show',
                excerpt: 'Primeira fila.',
                placeLabel: 'Fortaleza',
                somEm: 12),
          ]);

      await abrir(tester);

      expect(find.text('Apagados recentemente'), findsOneWidget);
      expect(find.text('Chapada'), findsOneWidget);
      expect(find.text('Jornada · desde março de 2026'), findsOneWidget);
      expect(find.text('Sete dias de trilha.'), findsOneWidget);
      expect(_prazo('some de vez em 30 dias'), findsOneWidget);
      expect(find.text('Show'), findsOneWidget);
      expect(find.text('Memória · 10 de março de 2026 · Fortaleza'), findsOneWidget);
      expect(find.text('Primeira fila.'), findsOneWidget);
      expect(_prazo('some de vez em 12 dias'), findsOneWidget);
      expect(find.text('RESTAURAR'), findsNWidgets(2));
    });

    testWidgets('na janela larga a lista é uma coluna de leitura, não estica',
        (tester) async {
      paginas[''] = () => _json([
            _apagado('memory', 'm1', title: 'Show', somEm: 30),
          ]);

      await abrir(tester, tamanho: const Size(1280, 800));

      // Esticado, o cartão tinha 1230pt e o botão ficava a um palmo do nome.
      final cartao = tester.getRect(find.byType(SJCard).first);
      expect(cartao.width, SJLayout.sheet);
      expect(cartao.center.dx, 640);
      // O título da página começa na mesma margem da coluna.
      expect(
        tester.getRect(find.text('Apagados recentemente')).left,
        cartao.left,
      );
    });

    testWidgets('no celular a lista vai de margem a margem', (tester) async {
      paginas[''] = () => _json([
            _apagado('memory', 'm1', title: 'Show', somEm: 30),
          ]);

      await abrir(tester);

      final cartao = tester.getRect(find.byType(SJCard).first);
      expect(cartao.left, SJSpace.screenX);
      expect(cartao.right, 390 - SJSpace.screenX);
    });

    testWidgets('no celular estreito o prazo quebra antes de "em", sem deixar '
        '"dias" sozinho', (tester) async {
      paginas[''] = () => _json([
            _apagado('memory', 'm1', title: 'Show', somEm: 30),
          ]);

      await abrir(tester, tamanho: const Size(360, 1800));

      // Ao lado do botão não cabe a frase inteira. O que a segura junta são
      // espaços que não se partem: "em 30 dias" desce inteiro.
      final texto = tester.widget<Text>(_prazo('some de vez em 30 dias'));
      expect(texto.data, 'some de vez em\u00A030\u00A0dias');
      expect(tester.takeException(), isNull);
    });

    testWidgets('memória sem título aparece pelo começo do texto, uma vez só',
        (tester) async {
      paginas[''] = () => _json([
            _apagado('memory', 'm1', excerpt: 'Fim de tarde na praia.'),
          ]);

      await abrir(tester);

      expect(find.text('Fim de tarde na praia.'), findsOneWidget);
    });

    testWidgets('a foto do item aparece quando ele tem uma', (tester) async {
      paginas[''] = () => _json([
            _apagado('memory', 'm1',
                title: 'Show', imageUrl: 'https://fotos.test/a.jpg?token=1'),
            _apagado('memory', 'm2', title: 'Praia'),
          ]);

      await abrir(tester);

      expect(find.byType(SJNetworkImage), findsOneWidget);
    });

    testWidgets('vazia: diz o que aparece ali e por quanto tempo',
        (tester) async {
      await abrir(tester);

      expect(find.text('Nada apagado por aqui.'), findsOneWidget);
      expect(find.textContaining('30 dias'), findsWidgets);
      expect(find.text('RESTAURAR'), findsNothing);
    });

    testWidgets('chegando ao fim, busca a página seguinte', (tester) async {
      paginas[''] = () => _json(
            [for (var i = 0; i < 20; i++) _apagado('memory', 'a$i', title: 'Item a$i')],
            proximo: 'CURSOR-A',
          );
      paginas['CURSOR-A'] =
          () => _json([_apagado('memory', 'b0', title: 'Item b0')]);

      await abrir(tester, tamanho: const Size(390, 700));
      expect(find.text('Item b0'), findsNothing);

      await tester.drag(find.byType(CustomScrollView), const Offset(0, -3000));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      await tester.drag(find.byType(CustomScrollView), const Offset(0, -3000));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(
        pedidos.where((r) => r.url.queryParameters['cursor'] == 'CURSOR-A'),
        hasLength(1),
      );
      expect(find.text('Item b0'), findsOneWidget);
    });

    testWidgets('página só com o que este app não conhece não vira "vazia"',
        (tester) async {
      // Um servidor mais novo pode listar outro tipo. A página chega sem nada
      // que se possa mostrar, mas com mais páginas por trás: dizer "nada
      // apagado" esconderia o que está na seguinte.
      paginas[''] = () => _json(
            [_apagado('life_phase', 'f1', title: 'Faculdade')],
            proximo: 'CURSOR-A',
          );
      paginas['CURSOR-A'] =
          () => _json([_apagado('memory', 'm1', title: 'Show')]);

      await abrir(tester);
      await tester.pump(const Duration(milliseconds: 50));

      expect(find.text('Nada apagado por aqui.'), findsNothing);
      expect(find.text('Show'), findsOneWidget);
    });
  });

  group('restaurar', () {
    setUp(() {
      paginas[''] = () => _json([
            _apagado('journey', 'j1', title: 'Chapada', status: 'active'),
            _apagado('memory', 'm1', title: 'Show'),
          ]);
    });

    testWidgets('a memória volta: a linha sai e a tela avisa', (tester) async {
      voltas['/memories/m1/restore'] = () => _json(_memoriaDeVolta);
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(saidos('POST'), ['/memories/m1/restore']);
      expect(find.text('Show'), findsNothing);
      expect(find.text('Chapada'), findsOneWidget, reason: 'só a restaurada sai');
      expect(find.text('Memória restaurada.'), findsOneWidget);
    });

    testWidgets('a jornada volta no estado em que estava', (tester) async {
      voltas['/journeys/j1/restore'] = () => _json(_jornadaDeVolta('active'));
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').first);
      await tester.pumpAndSettle();

      expect(saidos('POST'), ['/journeys/j1/restore']);
      expect(find.text('Chapada'), findsNothing);
      expect(find.text('Jornada restaurada.'), findsOneWidget);
    });

    testWidgets('a jornada em curso que volta em pausa: o aviso diz por quê',
        (tester) async {
      voltas['/journeys/j1/restore'] = () => _json(_jornadaDeVolta('paused'));
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').first);
      await tester.pumpAndSettle();

      expect(
        find.text('Jornada restaurada em pausa: outra jornada está em curso.'),
        findsOneWidget,
      );
    });

    testWidgets('o aviso que explica a pausa fica o tempo de ser lido',
        (tester) async {
      voltas['/journeys/j1/restore'] = () => _json(_jornadaDeVolta('paused'));
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').first);
      await tester.pumpAndSettle();
      // Aos seis segundos — os quatro do padrão já passaram — ele continua.
      await tester.pump(const Duration(seconds: 5));
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();

      expect(
        find.text('Jornada restaurada em pausa: outra jornada está em curso.'),
        findsOneWidget,
      );
    });

    testWidgets('sessão vencida ao restaurar leva ao login', (tester) async {
      voltas['/memories/m1/restore'] =
          () => _json({'detail': 'Não autenticado.'}, status: 401);
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(find.text('ROTA /login'), findsOneWidget);
    });

    testWidgets('restaurou a última: a lista vira o estado vazio',
        (tester) async {
      paginas[''] = () => _json([_apagado('memory', 'm1', title: 'Show')]);
      voltas['/memories/m1/restore'] = () => _json(_memoriaDeVolta);
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR'));
      await tester.pumpAndSettle();

      expect(find.text('Nada apagado por aqui.'), findsOneWidget);
    });

    testWidgets('o prazo venceu no meio: a linha sai e a tela diz que passou',
        (tester) async {
      voltas['/memories/m1/restore'] =
          () => _json({'detail': 'Memória não encontrada.'}, status: 404);
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(find.text('Show'), findsNothing);
      expect(
        find.text('Esta memória não pode mais ser restaurada: o prazo de 30 '
            'dias terminou.'),
        findsOneWidget,
      );
    });

    testWidgets('o servidor falhou: a linha fica e dá para tentar de novo',
        (tester) async {
      var tentativas = 0;
      voltas['/memories/m1/restore'] = () => ++tentativas == 1
          ? _json({'detail': 'Erro interno.'}, status: 500)
          : _json(_memoriaDeVolta);
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(find.text('Show'), findsOneWidget, reason: 'nada voltou: a linha fica');
      expect(find.text('Memória restaurada.'), findsNothing);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(tentativas, 2);
      expect(find.text('Show'), findsNothing);
    });

    testWidgets('servidor que ainda não conhece a rota: explica, sem "Not Found"',
        (tester) async {
      // `voltas` vazio: o cliente falso responde 404 "Not Found", como o
      // FastAPI responde a uma rota que não existe.
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(find.textContaining('Not Found'), findsNothing);
      expect(find.textContaining('o servidor precisa ser atualizado'), findsOneWidget);
      expect(find.text('Show'), findsOneWidget, reason: 'continua guardada');
    });

    testWidgets('sair da tela com a volta a caminho: o resultado ainda é dito',
        (tester) async {
      final presa = Completer<http.Response>();
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        if (r.method == 'GET') return paginas['']!();
        return presa.future;
      }));
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(390, 1800);
      addTearDown(tester.view.reset);
      await tester.pumpWidget(MaterialApp(
        theme: buildSjTheme(sjLight),
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => Navigator.of(context).push(MaterialPageRoute<void>(
                builder: (_) => TrashScreen(now: () => _agora),
              )),
              child: const Text('CONFIGURAÇÕES'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('CONFIGURAÇÕES'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pump();
      await tester.tap(find.bySemanticsLabel('Voltar'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(find.byType(TrashScreen), findsNothing);

      presa.complete(_json(_memoriaDeVolta));
      await tester.pumpAndSettle();

      expect(find.text('Memória restaurada.'), findsOneWidget);
    });

    testWidgets('sessão vencida com a pessoa já fora da lista: o aviso diz '
        'onde restaurar', (tester) async {
      final presa = Completer<http.Response>();
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        if (r.method == 'GET') return paginas['']!();
        return presa.future;
      }));
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(390, 1800);
      addTearDown(tester.view.reset);
      await tester.pumpWidget(MaterialApp(
        theme: buildSjTheme(sjLight),
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => Navigator.of(context).push(MaterialPageRoute<void>(
                builder: (_) => TrashScreen(now: () => _agora),
              )),
              child: const Text('CONFIGURAÇÕES'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('CONFIGURAÇÕES'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pump();
      await tester.tap(find.bySemanticsLabel('Voltar'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(find.byType(TrashScreen), findsNothing);

      presa.complete(_json({'detail': 'Não autenticado.'}, status: 401));
      await tester.pumpAndSettle();

      // A tela que mandaria ao login já não existe. Calar deixaria a pessoa
      // sem saber que a memória não voltou.
      expect(
        find.text('Sua sessão terminou. Entre de novo e restaure em '
            'Configurações › Apagados recentemente.'),
        findsOneWidget,
      );
    });

    testWidgets('dois toques seguidos no mesmo Restaurar viram um pedido só',
        (tester) async {
      final presa = Completer<http.Response>();
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        if (r.method == 'GET') return paginas['']!();
        return presa.future;
      }));
      await abrir(tester);

      // Sem redesenhar entre um toque e outro: o segundo ainda encontra o
      // botão de antes, ligado. É o dedo que bate duas vezes no mesmo quadro.
      await tester.tap(find.text('RESTAURAR').last);
      await tester.tap(find.text('RESTAURAR').last, warnIfMissed: false);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(saidos('POST'), ['/memories/m1/restore']);

      presa.complete(_json(_memoriaDeVolta));
      await tester.pumpAndSettle();
      expect(find.text('Memória restaurada.'), findsOneWidget);
    });

    testWidgets('enquanto uma volta está a caminho, as outras linhas esperam',
        (tester) async {
      final presa = Completer<http.Response>();
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        if (r.method == 'GET') return paginas['']!();
        return presa.future;
      }));
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pump();
      // O rótulo da linha em andamento deu lugar ao indicador; a outra linha
      // está desligada até esta resposta chegar.
      expect(find.text('RESTAURAR'), findsOneWidget);
      await tester.tap(find.text('RESTAURAR'), warnIfMissed: false);
      await tester.pump();

      expect(saidos('POST'), ['/memories/m1/restore']);

      presa.complete(_json(_memoriaDeVolta));
      await tester.pumpAndSettle();
      expect(find.text('Memória restaurada.'), findsOneWidget);
    });
  });

  group('quando a lista não abre', () {
    testWidgets('servidor fora do ar: a notícia é essa, e dá para tentar de novo',
        (tester) async {
      var tentativas = 0;
      paginas[''] = () => ++tentativas == 1
          ? _json({'detail': 'Serviço indisponível.'}, status: 503)
          : _json([_apagado('memory', 'm1', title: 'Show')]);

      await abrir(tester);
      expect(find.text('O servidor está fora do ar.'), findsOneWidget);

      await tester.tap(find.text('TENTAR DE NOVO'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(find.text('Show'), findsOneWidget);
    });

    testWidgets('servidor que ainda não tem a lista: diz isso, e que nada se perdeu',
        (tester) async {
      paginas[''] = () => _json({'detail': 'Not Found'}, status: 404);

      await abrir(tester);

      expect(find.textContaining('Not Found'), findsNothing);
      expect(find.text('Ainda não dá para ver por aqui.'), findsOneWidget);
      expect(find.textContaining('Nada se perdeu'), findsOneWidget);
      expect(find.text('TENTAR DE NOVO'), findsNothing,
          reason: 'tentar de novo não muda nada: quem muda é o servidor');
    });

    testWidgets('sessão vencida leva ao login', (tester) async {
      paginas[''] = () => _json({'detail': 'Não autenticado.'}, status: 401);

      await abrir(tester);
      await tester.pumpAndSettle();

      expect(find.text('ROTA /login'), findsOneWidget);
    });
  });

  group('quando a lista não chega inteira', () {
    // A lista que já está na tela não some por causa de uma leitura que falhou
    // — mas a falha também não pode passar calada: a pessoa decide o que
    // restaurar olhando para ela.
    testWidgets('atualizar que falha não apaga a lista: diz que é a de antes',
        (tester) async {
      var leituras = 0;
      paginas[''] = () => ++leituras == 2
          ? _json({'detail': 'Serviço indisponível.'}, status: 503)
          : _json([_apagado('memory', 'm1', title: 'Show')]);

      await abrir(tester);
      expect(find.textContaining('como estava'), findsNothing);

      // Puxar para atualizar.
      await tester.fling(
          find.byType(CustomScrollView), const Offset(0, 800), 1000);
      await tester.pumpAndSettle();

      expect(leituras, 2);
      expect(find.text('Show'), findsOneWidget);
      expect(
        find.text('Não deu para atualizar agora — você está vendo a lista '
            'como estava.'),
        findsOneWidget,
      );

      // Na leitura seguinte que dá certo, o aviso sai.
      await tester.fling(
          find.byType(CustomScrollView), const Offset(0, 800), 1000);
      await tester.pumpAndSettle();

      expect(leituras, 3);
      expect(find.textContaining('como estava'), findsNothing);
    });

    testWidgets('a página seguinte não veio: o rodapé diz por quê e deixa '
        'pedir de novo', (tester) async {
      var tentativas = 0;
      paginas[''] = () => _json(
            [_apagado('memory', 'm1', title: 'Show')],
            proximo: 'CURSOR-A',
          );
      paginas['CURSOR-A'] = () => ++tentativas == 1
          ? _json({'detail': 'Serviço indisponível.'}, status: 503)
          : _json([_apagado('memory', 'b0', title: 'Item b0')]);

      // A primeira página não enche a tela: a seguinte é pedida sozinha.
      await abrir(tester);
      await tester.pump(const Duration(milliseconds: 50));

      expect(find.text('Show'), findsOneWidget);
      expect(find.textContaining('fora do ar'), findsOneWidget,
          reason: 'um botão sozinho não diz o que aconteceu');

      await tester.tap(find.text('CARREGAR MAIS'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(tentativas, 2);
      expect(find.text('Item b0'), findsOneWidget);
      expect(find.textContaining('fora do ar'), findsNothing);
    });
  });

  group('leituras que se cruzam', () {
    testWidgets('atualizar com a página seguinte a caminho: a página velha '
        'não entra na lista nova', (tester) async {
      // Há mais de uma página. Duas coisas foram restauradas em outro aparelho
      // e a pessoa atualiza com a segunda página ainda a caminho: a lista nova
      // começa dois itens adiante, e a página velha repetiria os dois últimos.
      final itens = [
        for (var i = 0; i < 22; i++) _apagado('memory', 'a$i', title: 'Item a$i'),
      ];
      final velha = Completer<http.Response>();
      var leituras = 0;
      paginas[''] = () => ++leituras == 1
          ? _json(itens.sublist(0, 20), proximo: 'CURSOR-A')
          : _json(itens.sublist(2, 22), proximo: 'CURSOR-B');
      paginas['CURSOR-B'] =
          () => _json([_apagado('memory', 'b0', title: 'Item b0')]);
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        final cursor = r.url.queryParameters['cursor'] ?? '';
        if (cursor == 'CURSOR-A') return velha.future;
        return paginas[cursor]!();
      }));

      // Alta: a lista inteira fica montada, e a página seguinte é pedida
      // sozinha porque a primeira não enche a tela.
      await abrir(tester, tamanho: const Size(390, 6000));
      expect(cursores(), ['', 'CURSOR-A']);

      unawaited(tester
          .state<RefreshIndicatorState>(find.byType(RefreshIndicator))
          .show());
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      velha.complete(_json(itens.sublist(20, 22)));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await tester.pump(const Duration(seconds: 1));

      expect(find.text('Item a0'), findsNothing);
      expect(find.text('Item a20'), findsOneWidget, reason: 'sem repetir');
      expect(find.text('Item a21'), findsOneWidget, reason: 'sem repetir');
      expect(find.text('Item b0'), findsOneWidget,
          reason: 'a continuação é a da lista nova, não a da velha');
    });

    testWidgets('restaurar com uma atualização a caminho: a linha que voltou '
        'não reaparece', (tester) async {
      final lista = [
        _apagado('journey', 'j1', title: 'Chapada', status: 'active'),
        _apagado('memory', 'm1', title: 'Show'),
      ];
      final atualizacao = Completer<http.Response>();
      var leituras = 0;
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        if (r.method == 'GET') {
          return ++leituras == 1 ? _json(lista) : atualizacao.future;
        }
        return _json(_memoriaDeVolta);
      }));
      await abrir(tester);

      unawaited(tester
          .state<RefreshIndicatorState>(find.byType(RefreshIndicator))
          .show());
      await tester.pump();
      // O indicador só pede a leitura depois de descer.
      await tester.pump(const Duration(seconds: 1));
      expect(leituras, 2, reason: 'a atualização já saiu, e ainda não voltou');
      await tester.tap(find.text('RESTAURAR').last);
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.text('Show'), findsNothing);

      // O servidor leu a lista ANTES de a volta gravar: ela ainda traz a
      // memória que acabou de voltar.
      atualizacao.complete(_json(lista));
      await tester.pumpAndSettle();

      expect(find.text('Show'), findsNothing);
      expect(find.text('Chapada'), findsOneWidget);
    });

    testWidgets('depois de a página seguinte falhar, rolar não pede de novo '
        'sozinho', (tester) async {
      var tentativas = 0;
      paginas[''] = () => _json(
            [for (var i = 0; i < 20; i++) _apagado('memory', 'a$i', title: 'Item a$i')],
            proximo: 'CURSOR-A',
          );
      paginas['CURSOR-A'] = () {
        tentativas++;
        return _json({'detail': 'Serviço indisponível.'}, status: 503);
      };

      await abrir(tester, tamanho: const Size(390, 700));
      Future<void> rolar(double dy) async {
        await tester.drag(find.byType(CustomScrollView), Offset(0, dy));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));
      }

      await rolar(-3000);
      await rolar(-3000);
      expect(tentativas, 1);
      expect(find.textContaining('fora do ar'), findsOneWidget);

      // Sem conexão, cada movimento no fim da lista disparava outro pedido, e
      // o rodapé piscava entre o motivo e o indicador.
      await rolar(300);
      await rolar(-300);
      await rolar(200);
      await rolar(-3000);
      expect(tentativas, 1, reason: 'quem pede de novo é o botão');

      await tester.tap(find.text('CARREGAR MAIS'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(tentativas, 2);
    });
  });

  group('quando o servidor responde o que o app não entende', () {
    // Um 200 que não é o JSON esperado: a página de um proxy, ou uma API mais
    // nova. Não chega como `ApiError` — e não pode virar um giro sem fim nem
    // uma lista travada.
    http.Response pagina() => http.Response('<html>manutenção</html>', 200);

    testWidgets('a lista: vira uma falha com "Tentar de novo"', (tester) async {
      var leituras = 0;
      paginas[''] = () => ++leituras == 1
          ? pagina()
          : _json([_apagado('memory', 'm1', title: 'Show')]);

      await abrir(tester);

      expect(tester.takeException(), isNull);
      expect(find.byType(SJSpinner), findsNothing);
      expect(find.text('Nada apagado por aqui.'), findsNothing);

      await tester.tap(find.text('TENTAR DE NOVO'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.text('Show'), findsOneWidget);
    });

    testWidgets('a página seguinte: o rodapé diz o que houve e deixa pedir '
        'de novo', (tester) async {
      var tentativas = 0;
      paginas[''] = () => _json(
            [_apagado('memory', 'm1', title: 'Show')],
            proximo: 'CURSOR-A',
          );
      paginas['CURSOR-A'] = () => ++tentativas == 1
          ? pagina()
          : _json([_apagado('memory', 'b0', title: 'Item b0')]);

      await abrir(tester);
      await tester.pump(const Duration(milliseconds: 50));

      expect(tester.takeException(), isNull);
      expect(find.text('Show'), findsOneWidget);
      expect(find.byType(SJSpinner), findsNothing);

      await tester.tap(find.text('CARREGAR MAIS'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.text('Item b0'), findsOneWidget);
    });

    testWidgets('restaurar: a lista destrava e a tela diz que não deu para '
        'saber', (tester) async {
      paginas[''] = () => _json([
            _apagado('journey', 'j1', title: 'Chapada', status: 'active'),
            _apagado('memory', 'm1', title: 'Show'),
          ]);
      voltas['/memories/m1/restore'] = pagina;
      await abrir(tester);

      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();

      expect(tester.takeException(), isNull);
      expect(find.textContaining('Não deu para saber se voltou'), findsOneWidget);
      expect(find.text('Show'), findsOneWidget, reason: 'sem certeza, a linha fica');
      // As duas linhas voltam a aceitar o toque: antes, a que girava ficava
      // girando e a outra ficava desligada até a pessoa sair da tela.
      expect(find.text('RESTAURAR'), findsNWidgets(2));

      voltas['/memories/m1/restore'] = () => _json(_memoriaDeVolta);
      await tester.tap(find.text('RESTAURAR').last);
      await tester.pumpAndSettle();
      expect(find.text('Show'), findsNothing);
    });
  });

  group('a porta', () {
    // O app de verdade, com sessão salva: o que se prende aqui é a ligação —
    // a linha existe em Configurações, é tocável e a rota está registrada.
    setUp(() {
      SharedPreferences.setMockInitialValues({'sj_access_token': 'token-salvo'});
      Api.instance.debugSetToken(null);
      PhaseStore.instance.clear();
      Api.instance.swapClient(MockClient((r) async {
        pedidos.add(r);
        final Object corpo = switch (r.url.path) {
          '/me/profile' => const {
              'identity': {
                'id': 'u1',
                'name': 'Ana Lima',
                'email': 'ana@example.com',
                'joined_at': '2026-03-14T12:00:00Z',
              },
              'stats': {'memories': 0, 'journeys': 0},
              'passport': <dynamic>[],
            },
          '/map' => const <String, dynamic>{},
          _ => const <dynamic>[],
        };
        return _json(corpo);
      }));
    });

    tearDown(PhaseStore.instance.clear);

    testWidgets('Configurações › Backup e dados leva aos apagados',
        (tester) async {
      // Alta de propósito: Configurações é uma lista preguiçosa, e a seção
      // "Backup e dados" fica abaixo da dobra de uma tela comum.
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(390, 2400);
      addTearDown(tester.view.reset);
      // Sem `pumpAndSettle`: o bootstrap tem um indicador que gira para sempre.
      await tester.pumpWidget(SomeJourneyApp(tema: SjThemeController()));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await tester.pump(const Duration(seconds: 1));
      tester
          .state<NavigatorState>(find.byType(Navigator).first)
          .pushNamed('/settings');
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(find.byType(SettingsScreen), findsOneWidget);

      await tester.ensureVisible(find.text('Apagados recentemente'));
      await tester.pump();
      await tester.tap(find.text('Apagados recentemente'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));

      expect(find.byType(TrashScreen), findsOneWidget);
      expect(pedidos.where((r) => r.url.path == '/trash'), hasLength(1));
      expect(find.text('Nada apagado por aqui.'), findsOneWidget);
    });
  });

  testWidgets('as ações são do design system, não do Material cru',
      (tester) async {
    paginas[''] = () => _json([_apagado('memory', 'm1', title: 'Show')]);

    await abrir(tester);

    expect(find.byType(SJButton), findsOneWidget);
    expect(find.byType(ElevatedButton), findsNothing);
    expect(find.byType(TextButton), findsNothing);
    expect(find.byType(CircularProgressIndicator), findsNothing);
  });
}
