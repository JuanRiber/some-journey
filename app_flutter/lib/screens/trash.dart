import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../api.dart';
import '../design/components.dart';
import '../design/illustrations.dart';
import '../design/sj_theme.dart';
import '../design/tokens.dart';
import '../features/trash/restore.dart';
import '../features/trash/trash_domain.dart';
import '../widgets/api_error_view.dart';
import '../widgets/sj_image.dart';

/// # Apagados recentemente — a volta do toque errado.
///
/// **Por que existe:** o que a pessoa apaga fica guardado por 30 dias "para o
/// toque errado ter volta" — e não havia tela para voltar: só mexendo no
/// banco. Aqui está a lista do que ainda pode ser restaurado, com quanto tempo
/// cada coisa ainda tem.
///
/// **O que aparece:** memórias e jornadas, juntas e em ordem de exclusão — é
/// como a pessoa procura ("apaguei ontem"), e não por tipo. Foto e música
/// tiradas uma a uma não vêm para cá: o arquivo da foto sai na hora.
///
/// **O que "Restaurar" faz:** a memória volta com as fotos, as músicas e o
/// lugar que tinha na jornada; a jornada volta com os pontos e os percursos. A
/// regra mora no backend (`trash_service`); esta tela só pede e conta o que
/// aconteceu.
///
/// **Estados:** carregando; vazia (diz o que apareceria ali); a lista; a falha
/// pela natureza dela ([ApiErrorView]); e o servidor que ainda não conhece a
/// rota — o app e a API são publicados separados, e "Not Found" não é notícia
/// que se dê a ninguém. Com a lista já na tela, uma leitura que falha não a
/// apaga: a releitura avisa que o que se vê é o de antes, e a página seguinte
/// que não veio diz por quê.
class TrashScreen extends StatefulWidget {
  const TrashScreen({super.key, this.now = DateTime.now});

  /// O relógio da tela. "Some de vez em 12 dias" depende de que dia é hoje, e
  /// um teste não pode depender disso.
  final DateTime Function() now;

  @override
  State<TrashScreen> createState() => _TrashScreenState();
}

class _TrashScreenState extends State<TrashScreen> {
  /// A que distância do fim a página seguinte é pedida.
  static const double _antesDoFim = 600;

  /// O lado da foto (ou do selo) que identifica a linha.
  static const double _miniatura = 56;

  final _rolagem = ScrollController();

  List<TrashItem>? _items;
  String? _nextCursor;
  bool _loadingMore = false;
  String _moreError = '';
  ApiError? _error;

  /// O item cuja volta está a caminho. Uma de cada vez: duas voltas juntas da
  /// mesma pessoa entram em fila no servidor de qualquer jeito, e uma linha
  /// girando é mais fácil de acompanhar do que três.
  String? _restoring;

  @override
  void initState() {
    super.initState();
    _rolagem.addListener(_pertoDoFim);
    _load();
  }

  @override
  void dispose() {
    _rolagem.dispose();
    super.dispose();
  }

  void _sair() =>
      Navigator.of(context).pushNamedAndRemoveUntil('/login', (_) => false);

  Future<void> _load() async {
    setState(() => _error = null);
    try {
      final page = await Api.instance.listTrash();
      if (!mounted) return;
      setState(() {
        _items = page.items;
        _nextCursor = page.nextCursor;
        _moreError = '';
      });
      _completar();
    } on ApiError catch (e) {
      if (!mounted) return;
      if (e.isUnauthorized) {
        _sair();
        return;
      }
      setState(() => _error = e);
    }
  }

  Future<void> _loadMore() async {
    final cursor = _nextCursor;
    if (cursor == null || _loadingMore) return;
    setState(() {
      _loadingMore = true;
      _moreError = '';
    });
    try {
      final page = await Api.instance.listTrash(cursor: cursor);
      if (!mounted) return;
      setState(() {
        _items = [...?_items, ...page.items];
        _nextCursor = page.nextCursor;
        _loadingMore = false;
      });
      _completar();
    } on ApiError catch (e) {
      if (!mounted) return;
      if (e.isUnauthorized) {
        _sair();
        return;
      }
      setState(() {
        _moreError = e.message;
        _loadingMore = false;
      });
    }
  }

  void _pertoDoFim() {
    if (!_rolagem.hasClients) return;
    final p = _rolagem.position;
    if (p.pixels >= p.maxScrollExtent - _antesDoFim) _loadMore();
  }

  /// Pede a página seguinte quando a que chegou não enche a tela.
  ///
  /// A rolagem só chama [_loadMore] se houver o que rolar. Uma página curta —
  /// porque a pessoa restaurou quase tudo, ou porque veio cheia de um tipo que
  /// este app não mostra — deixaria o indicador girando no rodapé para sempre,
  /// com mais itens esperando atrás dele.
  void _completar() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && _moreError.isEmpty) _pertoDoFim();
    });
  }

  Future<void> _restore(TrashItem item) async {
    if (_restoring != null) return;
    setState(() => _restoring = item.id);
    // Pego antes de esperar: se a pessoa voltar para Configurações com a volta
    // a caminho, o resultado ainda é dito — na tela em que ela estiver.
    final avisos = ScaffoldMessenger.of(context);
    final resultado =
        await restoreDeleted(item.kind, item.id, statusBefore: item.status);
    final falha = resultado.failure;
    if (falha != null && falha.isUnauthorized) {
      if (mounted) _sair();
      return;
    }
    if (mounted) {
      // Voltou, ou não está mais entre os apagados: nos dois casos a linha não
      // tem mais o que oferecer.
      final sai = falha == null || isGone(falha.status, falha.message);
      setState(() {
        _restoring = null;
        if (sai) {
          _items = [
            for (final i in _items ?? const <TrashItem>[])
              if (i.id != item.id || i.kind != item.kind) i,
          ];
        }
      });
      if (sai) _completar();
    }
    if (!avisos.mounted) return;
    avisos
      ..clearSnackBars()
      ..showSnackBar(
        falha == null
            ? SnackBar(content: Text(resultado.notice!))
            : SnackBar(
                duration: noticeReadingTime,
                content: Text(
                  restoreFailure(item.kind, falha.status, falha.message),
                ),
              ),
      );
  }

  @override
  Widget build(BuildContext context) {
    final s = SJTheme.of(context);
    return Scaffold(
      backgroundColor: s.bg,
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: _load,
          color: s.primary,
          backgroundColor: s.surface,
          child: LayoutBuilder(
            builder: (context, box) {
              // Na janela larga a lista é uma coluna de leitura, centrada: o
              // cartão esticado punha o botão a um palmo do nome. A margem é
              // padding DENTRO da rolagem, para a roda do mouse continuar
              // rolando de qualquer ponto da janela.
              final lado = math.max(
                SJSpace.screenX,
                (box.maxWidth - SJLayout.sheet) / 2,
              );
              return CustomScrollView(
                controller: _rolagem,
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [
                  SliverPadding(
                    padding: EdgeInsets.fromLTRB(lado, SJSpace.x2, lado, 0),
                    sliver: SliverToBoxAdapter(child: _cabecalho(s)),
                  ),
                  ..._body(s, lado),
                ],
              );
            },
          ),
        ),
      ),
    );
  }

  Widget _cabecalho(SJScheme s) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: Semantics(
              button: true,
              label: 'Voltar',
              child: IconButton(
                onPressed: () => Navigator.of(context).maybePop(),
                icon: Icon(Icons.arrow_back, color: s.ink, size: 22),
              ),
            ),
          ),
          const SizedBox(height: SJSpace.x4),
          const SJOverline('Backup e dados'),
          const SizedBox(height: SJSpace.x2),
          Text('Apagados recentemente', style: SJText.h1(color: s.ink)),
          const SizedBox(height: SJSpace.x2),
          Text(
            'O que você apaga fica guardado por $trashRetentionDays dias. '
            'Depois disso, some de vez.',
            style: SJText.bodySm(color: s.inkSoft),
          ),
          // Uma releitura que falha NÃO apaga a lista que já estava na tela —
          // mas também não passa calada: é olhando para ela que a pessoa
          // decide o que restaurar.
          if (_items != null && _error != null) ...[
            const SizedBox(height: SJSpace.x4),
            Text(
              'Não deu para atualizar agora — você está vendo a lista como '
              'estava.',
              style: SJText.caption(color: s.inkSoft),
            ),
          ],
          const SizedBox(height: SJSpace.x8),
        ],
      );

  Widget _dentro(Widget child, double lado) => SliverToBoxAdapter(
        child: Padding(
          padding: EdgeInsets.symmetric(horizontal: lado),
          child: child,
        ),
      );

  /// [lado] é a margem de cada lado da coluna (ver `build`).
  List<Widget> _body(SJScheme s, double lado) {
    final falha = _error;
    final items = _items;
    if (falha != null && items == null) {
      // O app chegou antes da API: a rota ainda não existe do outro lado.
      if (isMissingRoute(falha.status, falha.message)) {
        return [
          _dentro(
            const SJEmptyState(
              illustration:
                  SJIllustration(kind: SJIllustrationKind.empty, size: 120),
              title: 'Ainda não dá para ver por aqui.',
              body: 'O servidor precisa ser atualizado para mostrar esta '
                  'lista. Nada se perdeu: o que foi apagado continua guardado.',
            ),
            lado,
          ),
        ];
      }
      return [
        _dentro(
          ApiErrorView(
            error: falha,
            fallbackTitle: 'A lista do que foi apagado não abriu.',
            onRetry: _load,
            illustrationSize: 120,
          ),
          lado,
        ),
      ];
    }
    if (items == null) {
      return [
        const SliverToBoxAdapter(
          child: Padding(
            padding: EdgeInsets.only(top: SJSpace.x12),
            child: Center(child: SJSpinner()),
          ),
        ),
      ];
    }
    if (items.isEmpty && _nextCursor == null) {
      return [
        _dentro(
          const SJEmptyState(
            illustration:
                SJIllustration(kind: SJIllustrationKind.empty, size: 120),
            title: 'Nada apagado por aqui.',
            body: 'Quando você apagar uma memória ou uma jornada, ela fica '
                'nesta lista por $trashRetentionDays dias — para o toque '
                'errado ter volta.',
          ),
          lado,
        ),
      ];
    }
    final agora = widget.now();
    return [
      SliverPadding(
        padding: EdgeInsets.symmetric(horizontal: lado),
        sliver: SliverList.builder(
          itemCount: items.length,
          itemBuilder: (context, i) => _linha(s, items[i], agora),
        ),
      ),
      SliverPadding(
        padding: EdgeInsets.fromLTRB(lado, SJSpace.x3, lado, SJSpace.x12),
        sliver: SliverToBoxAdapter(child: _rodape(s)),
      ),
    ];
  }

  Widget _linha(SJScheme s, TrashItem item, DateTime agora) {
    final trecho = trashExcerpt(item);
    final girando = _restoring == item.id;
    return Padding(
      key: ValueKey('${item.kind.name}:${item.id}'),
      padding: const EdgeInsets.only(bottom: SJSpace.x3),
      child: SJCard(
        padding: const EdgeInsets.all(SJSpace.x5),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _foto(s, item),
                const SizedBox(width: SJSpace.x4),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        trashTitle(item),
                        style: SJText.title(color: s.ink),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                      ),
                      const SizedBox(height: SJSpace.x1),
                      Text(
                        trashSubtitle(item),
                        style: SJText.caption(color: s.inkSoft),
                      ),
                      if (trecho != null) ...[
                        const SizedBox(height: SJSpace.x2),
                        Text(
                          trecho,
                          style: SJText.bodySm(color: s.inkSoft),
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ],
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: SJSpace.x4),
            Row(
              children: [
                Expanded(
                  child: Text(
                    _semOrfa(expiryLabel(item.purgeAt, agora)),
                    style: SJText.caption(color: s.inkSoft),
                  ),
                ),
                const SizedBox(width: SJSpace.x3),
                SJButton(
                  label: 'Restaurar',
                  variant: SJButtonVariant.secondary,
                  loading: girando,
                  // Com uma volta a caminho, as outras linhas esperam.
                  onPressed: _restoring == null || girando
                      ? () => _restore(item)
                      : null,
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  /// A foto do item ou, sem foto, um selo que diz o que ele é.
  Widget _foto(SJScheme s, TrashItem item) {
    final selo = Icon(
      item.kind == TrashKind.memory
          ? Icons.place_outlined
          : Icons.route_outlined,
      color: s.inkFaint,
      size: 24,
    );
    final url = item.imageUrl;
    return ClipRRect(
      borderRadius: BorderRadius.circular(SJRadius.sm),
      child: Container(
        width: _miniatura,
        height: _miniatura,
        color: s.surfaceAlt,
        alignment: Alignment.center,
        child: url == null
            ? ExcludeSemantics(child: selo)
            : SJNetworkImage(
                url,
                width: _miniatura,
                height: _miniatura,
                errorBuilder: (_, _, _) => selo,
              ),
      ),
    );
  }

  /// Ao lado do botão, no celular estreito, a frase do prazo não cabe numa
  /// linha. Com os espaços de "em 30 dias" presos, ela quebra antes de "em" —
  /// e não deixa "dias" sozinho embaixo.
  static String _semOrfa(String prazo) {
    final em = prazo.lastIndexOf(' em ');
    if (em < 0) return prazo;
    return prazo.substring(0, em + 1) +
        prazo.substring(em + 1).replaceAll(' ', '\u00A0');
  }

  /// A continuação da lista enquanto houver páginas. Quando a seguinte não
  /// vem, o que já foi lido fica na tela, com o motivo e o caminho de volta —
  /// um botão sozinho não diz o que aconteceu.
  Widget _rodape(SJScheme s) {
    if (_moreError.isNotEmpty) {
      return Column(
        children: [
          Text(
            _moreError,
            style: SJText.bodySm(color: s.inkSoft),
            textAlign: TextAlign.center,
          ),
          const SizedBox(height: SJSpace.x4),
          SJButton(
            label: 'Carregar mais',
            variant: SJButtonVariant.secondary,
            onPressed: _loadMore,
          ),
        ],
      );
    }
    if (_nextCursor != null) return const Center(child: SJSpinner());
    return const SizedBox.shrink();
  }
}
