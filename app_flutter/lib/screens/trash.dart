import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';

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

  /// As linhas que saíram da lista nesta visita (voltaram, ou já não estavam
  /// entre os apagados), na ordem em que saíram. Uma leitura da lista que
  /// começou ANTES de uma delas sair pode chegar depois — ainda com ela.
  final _saidas = <String>[];

  static String _chave(TrashItem item) => '${item.kind.name}:${item.id}';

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
    final saidasAntes = _saidas.length;
    try {
      final page = await Api.instance.listTrash();
      if (!mounted) return;
      // O que a pessoa restaurou com esta leitura a caminho: o servidor pode
      // ter lido a lista antes de a volta gravar, e a linha reapareceria.
      final sairam = _saidas.skip(saidasAntes).toSet();
      setState(() {
        _items = [
          for (final item in page.items)
            if (!sairam.contains(_chave(item))) item,
        ];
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
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = unreadableAnswer());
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
      if (cursor != _nextCursor) {
        // A lista foi relida com esta página a caminho: ela continua uma
        // lista que não está mais na tela, e repetiria ou pularia linhas.
        // Fica de fora; a continuação certa é pedida a partir da lista nova.
        setState(() => _loadingMore = false);
        _completar();
        return;
      }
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
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _moreError = unreadableAnswer().message;
        _loadingMore = false;
      });
    }
  }

  void _pertoDoFim() {
    // Depois de uma página que falhou, quem pede de novo é o botão do rodapé:
    // sem conexão, cada movimento no fim da lista disparava outro pedido.
    if (!_rolagem.hasClients || _moreError.isNotEmpty) return;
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
      if (mounted) _pertoDoFim();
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
    // Com a tela ainda aqui, sessão vencida é o caminho do login. Se a pessoa
    // já saiu da lista, ninguém a leva até lá — e o aviso, mais abaixo, diz
    // que a volta não aconteceu e onde tentar depois de entrar.
    if (falha != null && falha.isUnauthorized && mounted) {
      _sair();
      return;
    }
    if (mounted) {
      // Voltou, ou não está mais entre os apagados: nos dois casos a linha não
      // tem mais o que oferecer.
      final sai = falha == null || isGone(falha.status, falha.message);
      setState(() {
        _restoring = null;
        if (sai) {
          _saidas.add(_chave(item));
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
            ? restoredSnackBar(resultado)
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
      key: ValueKey(_chave(item)),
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
            _FraseEAcao(
              frase: Text(
                _semOrfa(expiryLabel(item.purgeAt, agora)),
                style: SJText.caption(color: s.inkSoft),
              ),
              acao: SJButton(
                label: 'Restaurar',
                variant: SJButtonVariant.secondary,
                loading: girando,
                // Com uma volta a caminho, as outras linhas esperam.
                onPressed: _restoring == null || girando
                    ? () => _restore(item)
                    : null,
              ),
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

/// A frase do prazo e o botão dela: lado a lado, a frase com o que sobra da
/// largura — ou um embaixo do outro quando, ao lado, a frase teria de partir
/// uma palavra ao meio.
///
/// PORQUÊ um layout próprio, e não `Row` nem `Wrap`. A `Row` nunca desiste do
/// lado a lado: com a letra do sistema em 160%, no celular de 360, a frase
/// ficava com menos largura do que "em 30 dias", e em 300% a linha estourava o
/// cartão. O `Wrap` desiste cedo demais: mede a frase numa linha só e desce o
/// botão já com a letra normal, onde a frase em duas linhas cabe ao lado. A
/// pergunta certa usa as duas medidas ao mesmo tempo — "o que sobra ao lado do
/// botão dá para a palavra mais larga da frase?" —, e só quem faz o layout tem
/// as duas.
class _FraseEAcao extends MultiChildRenderObjectWidget {
  _FraseEAcao({required Widget frase, required Widget acao})
      : super(children: [frase, acao]);

  @override
  RenderObject createRenderObject(BuildContext context) => _RenderFraseEAcao();
}

class _Lugar extends ContainerBoxParentData<RenderBox> {}

/// Os dois filhos, nesta ordem: a frase e a ação. Nada acima pergunta o
/// tamanho antes de medir (`IntrinsicHeight` e afins), então só o layout de
/// verdade está escrito.
class _RenderFraseEAcao extends RenderBox
    with
        ContainerRenderObjectMixin<RenderBox, _Lugar>,
        RenderBoxContainerDefaultsMixin<RenderBox, _Lugar> {
  /// O vão entre a frase e a ação, nos dois arranjos.
  static const double _vao = SJSpace.x3;

  @override
  void setupParentData(RenderBox child) {
    if (child.parentData is! _Lugar) child.parentData = _Lugar();
  }

  @override
  void performLayout() {
    assert(constraints.hasBoundedWidth);
    final frase = firstChild!;
    final acao = lastChild!;
    final largura = constraints.maxWidth;

    // O botão ocupa a largura que lhe derem; a DELE é a do rótulo. Limitada à
    // do cartão: com a letra enorme o rótulo encurta, em vez de vazar.
    acao.layout(
      BoxConstraints.tightFor(
        width: math.min(acao.getMaxIntrinsicWidth(double.infinity), largura),
      ),
      parentUsesSize: true,
    );
    final sobra = largura - acao.size.width - _vao;
    // A menor largura em que um parágrafo não parte palavra é a da sua palavra
    // mais larga — e "em 30 dias" conta como uma (ver `_semOrfa`).
    final aoLado = sobra >= frase.getMinIntrinsicWidth(double.infinity);
    frase.layout(
      BoxConstraints.tightFor(width: aoLado ? sobra : largura),
      parentUsesSize: true,
    );

    final double altura;
    if (aoLado) {
      altura = math.max(frase.size.height, acao.size.height);
      _por(frase, Offset(0, (altura - frase.size.height) / 2));
      _por(
        acao,
        Offset(largura - acao.size.width, (altura - acao.size.height) / 2),
      );
    } else {
      altura = frase.size.height + _vao + acao.size.height;
      _por(frase, Offset.zero);
      _por(acao, Offset(0, frase.size.height + _vao));
    }
    size = constraints.constrain(Size(largura, altura));
  }

  static void _por(RenderBox filho, Offset onde) =>
      (filho.parentData! as _Lugar).offset = onde;

  @override
  void paint(PaintingContext context, Offset offset) =>
      defaultPaint(context, offset);

  @override
  bool hitTestChildren(BoxHitTestResult result, {required Offset position}) =>
      defaultHitTestChildren(result, position: position);
}
