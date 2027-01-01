// As regras de "Apagados recentemente" que não dependem de tela.
//
// O que a lista DIZ sobre cada item é o que decide se a pessoa o reconhece —
// "Memória sem título" onde havia um texto inteiro é uma linha que ninguém
// restaura — e quando ela diz que algo some. O prazo é o do servidor: se ele
// mudar lá e não aqui, a tela promete dias que não existem.

import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:some_journey/features/trash/trash_domain.dart';

Map<String, dynamic> _json({
  String kind = 'memory',
  String title = 'Praia',
  String? excerpt,
  String? occurredAt = '2026-03-10T00:00:00Z',
  String? placeLabel,
  String? status,
  String? startedAt,
  String? endedAt,
  String? imageUrl,
}) =>
    {
      'kind': kind,
      'id': 'x1',
      'title': title,
      'excerpt': excerpt,
      'occurred_at': kind == 'memory' ? occurredAt : null,
      'place_label': placeLabel,
      'status': status,
      'started_at': startedAt,
      'ended_at': endedAt,
      'image_url': imageUrl,
      'deleted_at': '2026-12-20T15:00:00Z',
      'purge_at': '2027-01-19T15:00:00Z',
    };

TrashItem _item({
  String kind = 'memory',
  String title = 'Praia',
  String? excerpt,
  String? occurredAt = '2026-03-10T00:00:00Z',
  String? placeLabel,
  String? status,
  String? startedAt,
  String? endedAt,
}) =>
    TrashItem.tryParse(_json(
      kind: kind,
      title: title,
      excerpt: excerpt,
      occurredAt: occurredAt,
      placeLabel: placeLabel,
      status: status,
      startedAt: startedAt,
      endedAt: endedAt,
    ))!;

void main() {
  group('ler o item', () {
    test('memória e jornada viram itens do seu tipo', () {
      final memoria = TrashItem.tryParse(_json(imageUrl: 'https://s/foto.jpg'))!;
      final jornada =
          TrashItem.tryParse(_json(kind: 'journey', title: 'Litoral', status: 'active'))!;

      expect(memoria.kind, TrashKind.memory);
      expect(memoria.id, 'x1');
      expect(memoria.imageUrl, 'https://s/foto.jpg');
      expect(memoria.purgeAt, '2027-01-19T15:00:00Z');
      expect(jornada.kind, TrashKind.journey);
      expect(jornada.status, 'active');
    });

    test('tipo que este app não conhece é ignorado, não adivinhado', () {
      // Um servidor mais novo pode passar a listar outra coisa (uma fase). O
      // app antigo não sabe restaurá-la: mostrar como "memória" faria o botão
      // chamar a rota errada.
      expect(TrashItem.tryParse(_json(kind: 'life_phase')), isNull);
    });
  });

  group('como o item se chama na lista', () {
    test('a memória com título usa o título, e mostra o texto por baixo', () {
      final m = _item(title: 'Show', excerpt: 'Primeira fila.');

      expect(trashTitle(m), 'Show');
      expect(trashExcerpt(m), 'Primeira fila.');
    });

    test('sem título, o começo do texto é o nome — e não se repete por baixo', () {
      final m = _item(title: '  ', excerpt: 'Fim de tarde na praia.');

      expect(trashTitle(m), 'Fim de tarde na praia.');
      expect(trashExcerpt(m), isNull);
    });

    test('sem título e sem texto, ainda assim a linha diz o que é', () {
      expect(trashTitle(_item(title: '')), 'Memória sem título');
    });

    test('a jornada usa o nome dela', () {
      final j = _item(kind: 'journey', title: 'Chapada', excerpt: 'Sete dias.');

      expect(trashTitle(j), 'Chapada');
      expect(trashExcerpt(j), 'Sete dias.');
    });
  });

  group('a linha de apoio', () {
    test('memória: o dia em que aconteceu e o lugar', () {
      final m = _item(placeLabel: 'Praia de Iracema, Fortaleza');

      expect(trashSubtitle(m), 'Memória · 10 de março de 2026 · Praia de Iracema, Fortaleza');
    });

    test('o dia da memória é lido em UTC, como em todo o app', () {
      // Meia-noite UTC é 21h do dia anterior em Fortaleza: lido no fuso do
      // aparelho, o dia escorregaria para 9 de março.
      expect(trashSubtitle(_item()), 'Memória · 10 de março de 2026');
    });

    test('jornada: o período, quando ela tem', () {
      expect(trashSubtitle(_item(kind: 'journey')), 'Jornada');
      expect(
        trashSubtitle(_item(kind: 'journey', startedAt: '2026-03-01T00:00:00Z')),
        'Jornada · desde março de 2026',
      );
      expect(
        trashSubtitle(_item(
          kind: 'journey',
          startedAt: '2026-03-01T00:00:00Z',
          endedAt: '2026-06-08T00:00:00Z',
        )),
        // O ano uma vez só, como na estante das jornadas.
        'Jornada · março — junho de 2026',
      );
      expect(
        trashSubtitle(_item(
          kind: 'journey',
          startedAt: '2025-12-20T00:00:00Z',
          endedAt: '2026-02-03T00:00:00Z',
        )),
        'Jornada · dezembro de 2025 — fevereiro de 2026',
      );
      expect(
        trashSubtitle(_item(
          kind: 'journey',
          startedAt: '2026-03-01T00:00:00Z',
          endedAt: '2026-03-08T00:00:00Z',
        )),
        'Jornada · março de 2026',
      );
    });
  });

  group('quando some de vez', () {
    // Meio-dia UTC: o mesmo dia do calendário em qualquer fuso entre -11 e +11,
    // para o teste não depender de onde roda.
    final agora = DateTime.parse('2027-01-07T12:00:00Z');

    test('conta em dias do calendário', () {
      expect(expiryLabel('2027-01-19T12:00:00Z', agora), 'some de vez em 12 dias');
      expect(expiryLabel('2027-01-09T12:00:00Z', agora), 'some de vez em 2 dias');
    });

    test('recém-apagado diz o prazo inteiro, não um dia a menos', () {
      final apagadoAgora = agora.add(const Duration(days: trashRetentionDays));

      expect(expiryLabel(apagadoAgora.toIso8601String(), agora), 'some de vez em 30 dias');
    });

    test('na véspera e no dia, diz amanhã e hoje', () {
      expect(expiryLabel('2027-01-08T12:00:00Z', agora), 'some de vez amanhã');
      expect(expiryLabel('2027-01-07T12:30:00Z', agora), 'some de vez hoje');
    });

    test('são dias do calendário de quem lê, não períodos de 24 horas', () {
      // Horas locais de propósito: a conta é feita no fuso do aparelho. Das 23h
      // de um dia à 1h de dois dias depois são 26 horas — "amanhã" estaria
      // errado por um dia inteiro.
      final onzeDaNoite = DateTime(2027, 1, 7, 23);
      final umaDaManha = DateTime(2027, 1, 9, 1).toUtc().toIso8601String();
      final logoDepoisDaMeiaNoite =
          DateTime(2027, 1, 8, 0, 30).toUtc().toIso8601String();

      expect(expiryLabel(umaDaManha, onzeDaNoite), 'some de vez em 2 dias');
      expect(expiryLabel(logoDepoisDaMeiaNoite, onzeDaNoite), 'some de vez amanhã');
    });

    test('prazo que já passou não vira número negativo', () {
      expect(expiryLabel('2027-01-05T12:00:00Z', agora), 'some de vez hoje');
    });
  });

  group('os avisos', () {
    test('cada coisa com o verbo que a tela dela usa', () {
      expect(deletedNotice(TrashKind.memory), 'Memória apagada.');
      expect(deletedNotice(TrashKind.journey), 'Jornada excluída.');
      expect(restoredNotice(TrashKind.memory), 'Memória restaurada.');
      expect(restoredNotice(TrashKind.journey), 'Jornada restaurada.');
    });

    test('jornada em curso que volta em pausa diz por quê', () {
      // Sem isso a pessoa restaura a viagem que estava fazendo e a encontra
      // pausada, sem explicação.
      expect(
        restoredNotice(TrashKind.journey, statusBefore: 'active', statusAfter: 'paused'),
        'Jornada restaurada em pausa: outra jornada está em curso.',
      );
      expect(
        restoredNotice(TrashKind.journey, statusBefore: 'paused', statusAfter: 'paused'),
        'Jornada restaurada.',
      );
      expect(
        restoredNotice(TrashKind.journey, statusBefore: 'active', statusAfter: 'active'),
        'Jornada restaurada.',
      );
    });
  });

  group('quando restaurar não dá certo', () {
    test('servidor que ainda não conhece a rota não vira "Not Found" na tela', () {
      // A API publicada pode estar numa versão anterior à do app: a rota não
      // existe lá, e o FastAPI responde 404 com "Not Found".
      final recado = restoreFailure(TrashKind.memory, 404, 'Not Found');

      expect(recado, isNot(contains('Not Found')));
      expect(recado, contains('servidor'));
      expect(recado, contains('$trashRetentionDays dias'));
    });

    test('o que passou do prazo diz que passou do prazo', () {
      expect(
        restoreFailure(TrashKind.memory, 404, 'Memória não encontrada.'),
        'Esta memória não pode mais ser restaurada: o prazo de 30 dias terminou.',
      );
      expect(
        restoreFailure(TrashKind.journey, 404, 'Jornada não encontrada.'),
        'Esta jornada não pode mais ser restaurada: o prazo de 30 dias terminou.',
      );
    });

    test('sessão vencida manda entrar de novo e diz onde restaurar', () {
      final recado = restoreFailure(TrashKind.journey, 401, 'Não autenticado.');

      expect(recado, contains('Entre de novo'));
      expect(recado, contains('Apagados recentemente'));
    });

    test('o resto é a frase que o servidor (ou o cliente) já escreveu', () {
      const disputa = 'Não foi possível restaurar agora. Tente de novo.';

      expect(restoreFailure(TrashKind.memory, 409, disputa), disputa);
      expect(restoreFailure(TrashKind.memory, 0, 'Sem conexão com o servidor.'),
          'Sem conexão com o servidor.');
    });

    test('rota que não existe: o 404 do framework ou de quem está na frente', () {
      // "Not Found" é o FastAPI; "Erro inesperado (404)." é o que o cliente
      // escreve quando o 404 nem é JSON (a página de um proxy).
      expect(isMissingRoute(404, 'Not Found'), isTrue);
      expect(isMissingRoute(404, 'Erro inesperado (404).'), isTrue);
      // O 404 com frase nossa é resposta de verdade: a rota existe.
      expect(isMissingRoute(404, 'Memória não encontrada.'), isFalse);
      expect(isMissingRoute(500, 'Not Found'), isFalse);
    });

    test('só o 404 de verdade tira o item da lista', () {
      expect(isGone(404, 'Jornada não encontrada.'), isTrue);
      // Servidor desatualizado: o item continua guardado, a linha fica.
      expect(isGone(404, 'Not Found'), isFalse);
      expect(isGone(500, 'Erro interno.'), isFalse);
      expect(isGone(0, 'Sem conexão com o servidor.'), isFalse);
    });
  });

  group('quando o Desfazer não dá certo', () {
    // O aviso com "Desfazer" some depois de usado. Se a volta falhou por algo
    // passageiro, a pessoa precisa saber que ainda há outro caminho.
    test('falha passageira aponta a lista de Configurações', () {
      final recado =
          undoFailure(TrashKind.memory, 0, 'Sem conexão com o servidor.');

      expect(recado, startsWith('Sem conexão com o servidor.'));
      expect(recado, contains('Configurações › Apagados recentemente'));
    });

    test('o que não tem outro caminho não promete um', () {
      // Prazo vencido e servidor desatualizado: a lista não resolveria.
      for (final (status, frase) in [
        (404, 'Memória não encontrada.'),
        (404, 'Not Found'),
      ]) {
        expect(
          undoFailure(TrashKind.memory, status, frase),
          restoreFailure(TrashKind.memory, status, frase),
        );
      }
    });

    test('sessão vencida já diz onde restaurar: não repete', () {
      final recado = undoFailure(TrashKind.journey, 401, 'Não autenticado.');

      expect('Apagados recentemente'.allMatches(recado), hasLength(1));
    });
  });

  test('o prazo dito no app é o do servidor', () {
    final config = File('../backend/app/core/config.py').readAsStringSync();

    expect(
      config,
      contains('PURGE_DELETED_AFTER_DAYS: int = Field(default=$trashRetentionDays'),
    );
  });
}
