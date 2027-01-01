/// # Restaurar — o mesmo gesto, pelas duas portas.
///
/// O que foi apagado volta por dois caminhos: o "Desfazer" do aviso que
/// aparece logo depois de apagar, e o "Restaurar" da lista em Configurações ›
/// Apagados recentemente. Os dois fazem a mesma chamada e contam o resultado
/// com a mesma voz — por isso a chamada e o aviso moram aqui, e não em cada
/// tela.
library;

import 'package:flutter/material.dart';

import '../../api.dart';
import 'trash_domain.dart';

/// Por quanto tempo fica na tela o aviso que a pessoa precisa LER e decidir.
///
/// O padrão do Material são quatro segundos: pouco para ler "Memória apagada",
/// perceber o engano e alcançar o botão — e pouco para uma frase que explica
/// por que a volta não deu certo. Oito é o dobro, ainda dentro do que a
/// própria diretriz recomenda (de quatro a dez).
const noticeReadingTime = Duration(seconds: 8);

/// Como terminou uma tentativa de restaurar.
class RestoreOutcome {
  const RestoreOutcome.restored(String this.notice) : failure = null;
  const RestoreOutcome.failed(ApiError this.failure) : notice = null;

  /// O que dizer quando voltou ("Memória restaurada."); null se não voltou.
  final String? notice;

  /// Por que não voltou; null se voltou.
  final ApiError? failure;

  bool get restored => failure == null;
}

/// Restaura a memória ou a jornada [id].
///
/// [statusBefore] é o estado em que a jornada estava ao ser apagada: com ele o
/// aviso consegue explicar a que estava em curso e voltou em pausa.
Future<RestoreOutcome> restoreDeleted(
  TrashKind kind,
  String id, {
  String? statusBefore,
}) async {
  try {
    switch (kind) {
      case TrashKind.memory:
        await Api.instance.restoreMemory(id);
        return RestoreOutcome.restored(restoredNotice(kind));
      case TrashKind.journey:
        final jornada = await Api.instance.restoreJourney(id);
        return RestoreOutcome.restored(restoredNotice(
          kind,
          statusBefore: statusBefore,
          statusAfter: jornada.status,
        ));
    }
  } on ApiError catch (e) {
    return RestoreOutcome.failed(e);
  }
}

/// Mostra "Memória apagada." com **Desfazer**.
///
/// PORQUÊ recebe o [messenger] e não um `BuildContext`: quem apaga SAI da tela
/// em seguida — o detalhe de algo apagado não tem o que mostrar. O aviso
/// precisa sobreviver a essa saída e aparecer na tela que ficou por baixo, e o
/// toque em "Desfazer" acontece quando a tela que apagou já não existe. Quem
/// chama pega o messenger ANTES de apagar (`ScaffoldMessenger.of(context)`);
/// daqui em diante ninguém toca no `context` dela.
///
/// O aviso some sozinho depois de [noticeReadingTime]; a lista de
/// Configurações é o caminho que fica. O `persist` é dito com todas as letras
/// porque o padrão do Flutter, para um aviso COM ação, é ficar na tela até
/// alguém tocar nele — e "Memória apagada" colado no rodapé pelo resto da
/// sessão deixa de ser um aviso. Só com leitor de tela ele espera: quem navega
/// por voz não alcança um botão em oito segundos.
void showDeletedNotice(
  ScaffoldMessengerState messenger, {
  required TrashKind kind,
  required String id,
  String? statusBefore,
}) {
  if (!messenger.mounted) return;
  messenger
    // Um aviso por vez: apagar duas coisas seguidas não deixa a segunda
    // esperando oito segundos atrás da primeira (que continua na lista).
    ..clearSnackBars()
    ..showSnackBar(SnackBar(
      duration: noticeReadingTime,
      persist:
          MediaQuery.maybeAccessibleNavigationOf(messenger.context) ?? false,
      content: Text(deletedNotice(kind)),
      action: SnackBarAction(
        label: 'Desfazer',
        onPressed: () => _undo(messenger, kind, id, statusBefore),
      ),
    ));
}

Future<void> _undo(
  ScaffoldMessengerState messenger,
  TrashKind kind,
  String id,
  String? statusBefore,
) async {
  final resultado = await restoreDeleted(kind, id, statusBefore: statusBefore);
  if (!messenger.mounted) return;
  final falha = resultado.failure;
  messenger.showSnackBar(
    falha == null
        ? SnackBar(content: Text(resultado.notice!))
        : SnackBar(
            duration: noticeReadingTime,
            content: Text(undoFailure(kind, falha.status, falha.message)),
          ),
  );
}
