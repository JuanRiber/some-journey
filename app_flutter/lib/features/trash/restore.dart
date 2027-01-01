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

/// A falha que não chegou como [ApiError]: o servidor respondeu, mas não com
/// o que este app sabe ler — a página de um proxy no lugar do JSON, ou uma API
/// mais nova com um campo diferente.
///
/// O cliente só transforma em [ApiError] o transporte e o status; o que vem
/// num 200 ilegível estoura como `FormatException` ou `TypeError`. Sem passar
/// por aqui, a exceção atravessava as telas: um giro sem fim na lista, uma
/// linha girando com as outras desligadas, um "Desfazer" que não dizia nada.
ApiError unreadableAnswer([String? message]) => ApiError(
      0,
      message ?? 'O servidor respondeu de um jeito que este app não entende.',
      kind: ApiFailure.serverError,
    );

/// Como terminou uma tentativa de restaurar.
class RestoreOutcome {
  const RestoreOutcome.restored(String this.notice, {this.explains = false})
      : failure = null;
  const RestoreOutcome.failed(ApiError this.failure)
      : notice = null,
        explains = false;

  /// O que dizer quando voltou ("Memória restaurada."); null se não voltou.
  final String? notice;

  /// A frase diz mais do que "voltou" — a jornada que volta em pausa, e por
  /// quê. Uma explicação pede o tempo de uma leitura ([noticeReadingTime]), e
  /// não o de uma confirmação.
  final bool explains;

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
        final aviso = restoredNotice(
          kind,
          statusBefore: statusBefore,
          statusAfter: jornada.status,
        );
        return RestoreOutcome.restored(
          aviso,
          explains: aviso != restoredNotice(kind),
        );
    }
  } on ApiError catch (e) {
    return RestoreOutcome.failed(e);
  } catch (_) {
    // Pode ter voltado e a resposta é que não se leu: não dá para afirmar nem
    // uma coisa nem outra. Restaurar de novo não faz mal — o que já voltou
    // responde 200.
    return RestoreOutcome.failed(unreadableAnswer(
      'Não deu para saber se voltou: o servidor respondeu de um jeito que '
      'este app não entende.',
    ));
  }
}

/// O aviso de que voltou, pelo tempo que a frase pede.
SnackBar restoredSnackBar(RestoreOutcome resultado) => resultado.explains
    ? SnackBar(duration: noticeReadingTime, content: Text(resultado.notice!))
    : SnackBar(content: Text(resultado.notice!));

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
/// por voz não alcança um botão em oito segundos. E, esperando, ganha um botão
/// de fechar ([_ComFechar]): a única saída não pode ser "Desfazer".
void showDeletedNotice(
  ScaffoldMessengerState messenger, {
  required TrashKind kind,
  required String id,
  String? statusBefore,
}) {
  if (!messenger.mounted) return;
  final espera =
      MediaQuery.maybeAccessibleNavigationOf(messenger.context) ?? false;
  final frase = Text(deletedNotice(kind));
  messenger
    // Um aviso por vez: apagar duas coisas seguidas não deixa a segunda
    // esperando oito segundos atrás da primeira (que continua na lista).
    ..clearSnackBars()
    ..showSnackBar(SnackBar(
      duration: noticeReadingTime,
      persist: espera,
      content: espera ? _ComFechar(messenger: messenger, child: frase) : frase,
      action: SnackBarAction(
        label: 'Desfazer',
        onPressed: () => _undo(messenger, kind, id, statusBefore),
      ),
    ));
}

/// A frase de um aviso que não some sozinho, com o botão que o fecha.
///
/// Sem ele, quem usa leitor de tela e apagou DE PROPÓSITO ficava com o aviso
/// na tela pelo resto da sessão — e os avisos seguintes, de qualquer tela,
/// presos na fila atrás dele, porque o app mostra um de cada vez.
///
/// PORQUÊ não o `showCloseIcon` do próprio `SnackBar`: o nome daquele botão
/// vem das traduções do Material, que este app não carrega — o leitor de tela
/// diria "Close".
class _ComFechar extends StatelessWidget {
  const _ComFechar({required this.messenger, required this.child});

  final ScaffoldMessengerState messenger;
  final Widget child;

  @override
  Widget build(BuildContext context) => Row(
        children: [
          Expanded(child: child),
          IconButton(
            tooltip: 'Fechar aviso',
            // A cor da frase: a que o tema já garante legível sobre o aviso.
            color: DefaultTextStyle.of(context).style.color,
            onPressed: () => messenger.hideCurrentSnackBar(
              reason: SnackBarClosedReason.dismiss,
            ),
            icon: const Icon(Icons.close, size: 20),
          ),
        ],
      );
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
        ? restoredSnackBar(resultado)
        : SnackBar(
            duration: noticeReadingTime,
            content: Text(undoFailure(kind, falha.status, falha.message)),
          ),
  );
}
