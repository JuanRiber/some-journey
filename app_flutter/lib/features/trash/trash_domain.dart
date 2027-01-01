/// # Apagados recentemente — CAMADA DE DOMÍNIO (Dart puro, zero Flutter).
///
/// O que a pessoa apaga fica guardado por um prazo "para o toque errado ter
/// volta". Aqui mora tudo o que as telas precisam SABER sobre essa volta sem
/// desenhar: o que é um item apagado, como ele se chama numa linha de lista,
/// quando some de vez e o que dizer depois de apagar, de restaurar e quando
/// restaurar não dá certo.
///
/// PORQUÊ fora das telas: o mesmo aviso aparece em dois lugares — logo depois
/// de apagar (o "Desfazer") e na lista de Configurações — e os dois têm de
/// falar com a mesma voz. Regra dentro de tela só se testa montando a tela.
library;

/// Por quantos dias o que foi apagado fica guardado.
///
/// É o padrão de `PURGE_DELETED_AFTER_DAYS` no backend, e um teste confere que
/// os dois dizem o mesmo: o número aparece em frases deste app, e frase não
/// acompanha configuração sozinha.
const trashRetentionDays = 30;

const _meses = [
  'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
  'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
];

/// O que pode ser restaurado. Foto e música tiradas uma a uma, fases e trechos
/// de GPS não têm volta por aqui.
enum TrashKind { memory, journey }

/// Uma memória ou uma jornada apagada que ainda pode voltar (`GET /trash`).
///
/// Traz só o que ajuda a RECONHECER o item numa linha: não é o detalhe — o
/// detalhe de algo apagado não existe; ele volta quando o item volta.
class TrashItem {
  const TrashItem({
    required this.kind,
    required this.id,
    required this.title,
    required this.deletedAt,
    required this.purgeAt,
    this.excerpt,
    this.occurredAt,
    this.placeLabel,
    this.status,
    this.startedAt,
    this.endedAt,
    this.imageUrl,
  });

  final TrashKind kind;
  final String id;

  /// Vazio quando a memória não tem título (ver [trashTitle]).
  final String title;

  /// O começo do texto da memória, ou da descrição da jornada.
  final String? excerpt;

  /// O dia da memória (um dia em UTC, como em todo o app).
  final String? occurredAt;
  final String? placeLabel;

  /// O estado em que a jornada estava ao ser apagada.
  final String? status;
  final String? startedAt;
  final String? endedAt;

  /// Primeira foto da memória, ou a capa escolhida da jornada. Assinada e
  /// temporária, como toda imagem do app.
  final String? imageUrl;
  final String deletedAt;

  /// O instante em que o servidor apaga de vez.
  final String purgeAt;

  /// Lê um item da lista — ou devolve null para um tipo que este app não
  /// conhece. Um servidor mais novo pode passar a listar outra coisa; mostrá-la
  /// como memória faria o "Restaurar" chamar a rota errada.
  static TrashItem? tryParse(Map<String, dynamic> j) {
    final kind = switch (j['kind']) {
      'memory' => TrashKind.memory,
      'journey' => TrashKind.journey,
      _ => null,
    };
    if (kind == null) return null;
    return TrashItem(
      kind: kind,
      id: j['id'] as String,
      title: (j['title'] as String?) ?? '',
      excerpt: j['excerpt'] as String?,
      occurredAt: j['occurred_at'] as String?,
      placeLabel: j['place_label'] as String?,
      status: j['status'] as String?,
      startedAt: j['started_at'] as String?,
      endedAt: j['ended_at'] as String?,
      imageUrl: j['image_url'] as String?,
      deletedAt: j['deleted_at'] as String,
      purgeAt: j['purge_at'] as String,
    );
  }
}

// ---------------------------------------------------------------------------
// Como o item aparece na lista
// ---------------------------------------------------------------------------

String trashKindLabel(TrashKind kind) => switch (kind) {
      TrashKind.memory => 'Memória',
      TrashKind.journey => 'Jornada',
    };

bool _temTitulo(TrashItem item) => item.title.trim().isNotEmpty;

/// O nome do item na lista.
///
/// Título de memória é opcional. Sem ele, o começo do texto é o melhor nome
/// que existe: é por ele que a pessoa reconhece o que apagou.
String trashTitle(TrashItem item) {
  if (_temTitulo(item)) return item.title.trim();
  final trecho = item.excerpt?.trim() ?? '';
  if (trecho.isNotEmpty) return trecho;
  return switch (item.kind) {
    TrashKind.memory => 'Memória sem título',
    TrashKind.journey => 'Jornada sem título',
  };
}

/// O trecho de texto por baixo do nome — ou null quando ele JÁ é o nome.
String? trashExcerpt(TrashItem item) {
  final trecho = item.excerpt?.trim() ?? '';
  if (trecho.isEmpty || !_temTitulo(item)) return null;
  return trecho;
}

String _mesAno(String iso) {
  final d = DateTime.parse(iso).toUtc();
  return '${_meses[d.month - 1]} de ${d.year}';
}

String _dia(String iso) {
  final d = DateTime.parse(iso).toUtc();
  return '${d.day} de ${_meses[d.month - 1]} de ${d.year}';
}

/// A linha de apoio: o que é, de quando e de onde.
///
/// "Memória · 10 de março de 2026 · Praia de Iracema" ou
/// "Jornada · março — junho de 2026" (dentro do mesmo ano, o ano aparece uma
/// vez só — como na estante das jornadas).
String trashSubtitle(TrashItem item) {
  final partes = <String>[trashKindLabel(item.kind)];
  switch (item.kind) {
    case TrashKind.memory:
      if (item.occurredAt != null) partes.add(_dia(item.occurredAt!));
      final lugar = item.placeLabel?.trim() ?? '';
      if (lugar.isNotEmpty) partes.add(lugar);
    case TrashKind.journey:
      final inicio = item.startedAt;
      final fim = item.endedAt;
      if (inicio != null && fim != null) {
        final a = _mesAno(inicio);
        final b = _mesAno(fim);
        final de = DateTime.parse(inicio).toUtc();
        final mesmoAno = de.year == DateTime.parse(fim).toUtc().year;
        partes.add(
          a == b
              ? a
              : mesmoAno
                  ? '${_meses[de.month - 1]} — $b'
                  : '$a — $b',
        );
      } else if (inicio != null) {
        partes.add('desde ${_mesAno(inicio)}');
      }
  }
  return partes.join(' · ');
}

/// "some de vez em 12 dias" — quanto falta para o servidor apagar de verdade.
///
/// Conta em dias do CALENDÁRIO de quem lê: o que foi apagado hoje "some em 30
/// dias" o dia inteiro, e não em 29 a partir do segundo seguinte. Na véspera e
/// no dia vira "amanhã" e "hoje", que é como se fala de um prazo curto.
String expiryLabel(String purgeAt, DateTime now) {
  final fim = DateTime.parse(purgeAt).toLocal();
  final hoje = now.toLocal();
  // Datas montadas em UTC: a diferença entre duas meias-noites locais pode ter
  // 23 ou 25 horas numa virada de horário de verão, e `inDays` cortaria um dia.
  final dias = DateTime.utc(fim.year, fim.month, fim.day)
      .difference(DateTime.utc(hoje.year, hoje.month, hoje.day))
      .inDays;
  if (dias <= 0) return 'some de vez hoje';
  if (dias == 1) return 'some de vez amanhã';
  return 'some de vez em $dias dias';
}

// ---------------------------------------------------------------------------
// Os avisos
// ---------------------------------------------------------------------------

/// O aviso logo depois de apagar — com o verbo que a tela de cada coisa usa
/// ("Apagar memória", "Excluir jornada").
String deletedNotice(TrashKind kind) => switch (kind) {
      TrashKind.memory => 'Memória apagada.',
      TrashKind.journey => 'Jornada excluída.',
    };

/// O aviso de que voltou.
///
/// Só uma jornada fica em curso por pessoa: a que estava em curso e volta com
/// outra já andando volta em pausa. Dizer isso evita a pessoa restaurar a
/// viagem que estava fazendo e encontrá-la pausada sem explicação.
String restoredNotice(
  TrashKind kind, {
  String? statusBefore,
  String? statusAfter,
}) {
  if (kind == TrashKind.memory) return 'Memória restaurada.';
  if (statusBefore == 'active' && statusAfter == 'paused') {
    return 'Jornada restaurada em pausa: outra jornada está em curso.';
  }
  return 'Jornada restaurada.';
}

/// A rota não existe no servidor que respondeu.
///
/// O app e a API são publicados separados, e o app pode chegar primeiro: aí
/// `GET /trash` e os dois "restaurar" caem no 404 do próprio framework ("Not
/// Found") ou de quem está na frente dele (uma página que nem é JSON — o
/// cliente a resume em "Erro inesperado (404)."). O 404 com frase NOSSA é
/// outra coisa: a rota existe e respondeu que o item não está mais lá.
bool isMissingRoute(int status, String message) {
  if (status != 404) return false;
  final frase = message.trim().toLowerCase();
  return frase == 'not found' || frase.startsWith('erro inesperado');
}

/// O item não está mais entre os apagados (o prazo terminou, ou já foi levado
/// de vez): a linha sai da lista, porque não há mais o que restaurar.
bool isGone(int status, String message) =>
    status == 404 && !isMissingRoute(status, message);

/// O que dizer quando restaurar não deu certo, a partir do status e da frase
/// que veio na falha.
///
/// Quase sempre a frase que chegou já serve (sem conexão, servidor fora do ar,
/// "tente de novo"). Três casos pedem outra:
///
/// - **404 "Not Found"**: a API publicada ainda não tem a rota — ela pode
///   estar numa versão anterior à do app. "Not Found" em inglês não diz nada a
///   ninguém; o que importa dizer é que nada se perdeu.
/// - **404 com frase nossa**: o prazo terminou.
/// - **401**: a sessão venceu no meio; a lista de Configurações continua lá.
String restoreFailure(TrashKind kind, int status, String message) {
  if (status == 401) {
    return 'Sua sessão terminou. Entre de novo e restaure em '
        'Configurações › Apagados recentemente.';
  }
  if (status == 404) {
    if (isMissingRoute(status, message)) {
      return 'Ainda não dá para restaurar por aqui: o servidor precisa ser '
          'atualizado. O que foi apagado fica guardado por '
          '$trashRetentionDays dias.';
    }
    return switch (kind) {
      TrashKind.memory =>
        'Esta memória não pode mais ser restaurada: o prazo de '
            '$trashRetentionDays dias terminou.',
      TrashKind.journey =>
        'Esta jornada não pode mais ser restaurada: o prazo de '
            '$trashRetentionDays dias terminou.',
    };
  }
  return message;
}

/// O mesmo, para o "Desfazer" que aparece logo depois de apagar.
///
/// Aquele aviso some depois de usado. Quando a volta falha por algo passageiro
/// (sem conexão, servidor fora do ar), a pessoa precisa saber que não perdeu a
/// chance: a lista de Configurações continua lá pelos 30 dias. Onde a lista
/// não resolveria (prazo vencido, servidor desatualizado) a frase fica como
/// está, e a da sessão vencida já diz onde restaurar.
String undoFailure(TrashKind kind, int status, String message) {
  final recado = restoreFailure(kind, status, message);
  if (status == 401 || status == 404) return recado;
  return '$recado Dá para tentar de novo em '
      'Configurações › Apagados recentemente.';
}
