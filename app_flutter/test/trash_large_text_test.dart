// "Apagados recentemente" no celular estreito, com a letra do sistema
// aumentada.
//
// Em cada linha da lista a frase do prazo ("some de vez em 30 dias") divide a
// largura com o botão "Restaurar". Com a letra em 200% o botão cresce, e para
// a frase sobrava uma tira: "em 30 dias" partia no meio da palavra; acima
// disso, a linha estourava a largura do cartão.
//
// PORQUÊ um arquivo só para isto: com a fonte de teste do Flutter todo
// caractere é um quadrado do tamanho da letra, e as larguras não dizem nada
// sobre a tela de verdade. Aqui as fontes do app são lidas dos arquivos — e
// fonte carregada vale para o processo inteiro, o que mudaria as medidas dos
// outros testes se eles morassem no mesmo arquivo.

import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:some_journey/api.dart';
import 'package:some_journey/design/components.dart';
import 'package:some_journey/design/theme.dart';
import 'package:some_journey/design/tokens.dart';
import 'package:some_journey/screens/trash.dart';

final _agora = DateTime.parse('2027-01-07T12:00:00Z');

Future<void> _carregar(String familia, List<String> arquivos) async {
  final fonte = FontLoader(familia);
  for (final arquivo in arquivos) {
    final bytes = File('assets/fonts/$arquivo').readAsBytesSync();
    fonte.addFont(Future.value(ByteData.sublistView(bytes)));
  }
  await fonte.load();
}

void main() {
  late http.Client anterior;

  setUpAll(() async {
    await _carregar('Inter', [
      'Inter-Regular.ttf',
      'Inter-Medium.ttf',
      'Inter-SemiBold.ttf',
    ]);
    await _carregar('IBM Plex Mono', [
      'IBMPlexMono-Regular.ttf',
      'IBMPlexMono-SemiBold.ttf',
      'IBMPlexMono-Bold.ttf',
    ]);
    await _carregar('Fraunces', ['Fraunces-Regular.ttf', 'Fraunces-SemiBold.ttf']);
  });

  setUp(() {
    SharedPreferences.setMockInitialValues(<String, Object>{});
    Api.instance.debugSetToken('letra-grande');
    anterior = Api.instance.swapClient(MockClient((r) async {
      return http.Response.bytes(
        utf8.encode(jsonEncode([
          {
            'kind': 'memory',
            'id': 'm1',
            'title': 'Show',
            'excerpt': null,
            'occurred_at': '2026-03-10T00:00:00Z',
            'place_label': null,
            'status': null,
            'started_at': null,
            'ended_at': null,
            'image_url': null,
            'deleted_at': _agora.toIso8601String(),
            'purge_at': _agora.add(const Duration(days: 30)).toIso8601String(),
          },
        ])),
        200,
        headers: {'content-type': 'application/json; charset=utf-8'},
      );
    }));
  });

  tearDown(() {
    Api.instance.swapClient(anterior);
    Api.instance.debugSetToken(null);
  });

  /// Abre a lista num celular de [largura] com a letra do sistema em [letra].
  Future<void> abrir(
    WidgetTester tester, {
    double largura = 360,
    double letra = 1,
  }) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = Size(largura, 2400);
    addTearDown(tester.view.reset);
    await tester.pumpWidget(MaterialApp(
      theme: buildSjTheme(sjLight),
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: TextScaler.linear(letra)),
        child: child!,
      ),
      home: TrashScreen(now: () => _agora),
    ));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
  }

  final prazo = find.byWidgetPredicate(
    (w) => w is Text && (w.data ?? '').startsWith('some de vez'),
  );

  RenderParagraph paragrafo(WidgetTester tester, Finder de) =>
      tester.renderObject<RenderParagraph>(
        find.descendant(of: de, matching: find.byType(RichText)).first,
      );

  for (final letra in [1.0, 1.3, 1.6, 2.0, 3.0]) {
    testWidgets('no celular de 360 com a letra em ${letra}x, a frase do prazo '
        'não parte palavra e nada vaza do cartão', (tester) async {
      await abrir(tester, letra: letra);

      expect(tester.takeException(), isNull);
      // A menor largura em que o parágrafo não parte uma palavra ao meio é a
      // da sua palavra mais larga ("em 30 dias" conta como uma: os espaços
      // dela não se partem).
      final frase = paragrafo(tester, prazo);
      expect(
        frase.size.width,
        greaterThanOrEqualTo(frase.getMinIntrinsicWidth(double.infinity) - 0.5),
        reason: 'a frase recebeu menos largura do que a sua palavra mais larga',
      );
      final cartao = tester.getRect(find.byType(SJCard));
      final botao = tester.getRect(find.byType(SJButton));
      expect(botao.left, greaterThanOrEqualTo(cartao.left));
      expect(botao.right, lessThanOrEqualTo(cartao.right));
    });
  }

  testWidgets('na letra normal, a frase e o botão ficam lado a lado',
      (tester) async {
    await abrir(tester);

    final frase = tester.getRect(prazo);
    final botao = tester.getRect(find.byType(SJButton));
    expect(frase.right, lessThanOrEqualTo(botao.left));
    expect(frase.center.dy, moreOrLessEquals(botao.center.dy, epsilon: 1));
    // E o botão continua encostado na borda direita do cartão.
    final cartao = tester.getRect(find.byType(SJCard));
    expect(botao.right, moreOrLessEquals(cartao.right - SJSpace.x5, epsilon: 1));
  });

  testWidgets('quando ao lado a frase teria de partir uma palavra, o botão '
      'desce para baixo dela', (tester) async {
    await abrir(tester, letra: 2);

    final frase = tester.getRect(prazo);
    final botao = tester.getRect(find.byType(SJButton));
    expect(botao.top, greaterThanOrEqualTo(frase.bottom));
    expect(botao.left, moreOrLessEquals(frase.left, epsilon: 1));
  });

  testWidgets('na janela larga, mesmo com a letra grande, cabem lado a lado',
      (tester) async {
    await abrir(tester, largura: 1280, letra: 2);

    final frase = tester.getRect(prazo);
    final botao = tester.getRect(find.byType(SJButton));
    expect(frase.right, lessThanOrEqualTo(botao.left));
    expect(frase.center.dy, moreOrLessEquals(botao.center.dy, epsilon: 1));
  });
}
