# 📱 Guia Oficial de Publicação na Google Play Store (Celular e Tablet) — NexFlow

A versão Android do **NexFlow** (`mobile-android/`) já está 100% pronta e configurada com o Package ID **`br.com.nexbrand.nexflow`** e suporte adaptativo para **Smartphones e Tablets (7" e 10")**.

---

## 🚀 Opção 1: Gerar o `.AAB` (Google Play Store) e `.APK` (Instalação Direta)

1. Abra a pasta `mobile-android` e dê dois cliques em **`build_android_playstore.bat`**.
2. Escolha:
   - **Opção 1 (`.AAB`)**: Gera o arquivo `app-release.aab` em `mobile-android/android/app/build/outputs/bundle/release/app-release.aab` pronto para enviar ao **Google Play Console**.
   - **Opção 2 (`.APK`)**: Gera o arquivo `app-debug.apk` para instalar imediatamente no seu celular e no seu tablet via cabo USB, Google Drive ou WhatsApp.

---

## 🔐 Como Gerar a Chave de Assinatura Oficial da Play Store (`.jks`)

Para subir o `.aab` em produção no Google Play Console, execute uma única vez no terminal dentro da pasta `mobile-android`:

```powershell
keytool -genkey -v -keystore nexflow-release-key.jks -keyalg RSA -keysize 2048 -validity 10000 -alias nexflow
```

---

## 📋 Dados Prontos para Preencher no Google Play Console

- **Nome do App**: `NexFlow — Ditado IA & Prompt`
- **Package ID**: `br.com.nexbrand.nexflow`
- **Categoria**: `Produtividade`
- **Suporte a Tablets**: Já ativado no `AndroidManifest.xml` (`largeScreens="true"`, `xlargeScreens="true"`, `resizeableActivity="true"`, `hardware.telephony required="false"` — isso garante que o app apareça disponível para download tanto em celulares quanto em todos os tablets Android na Play Store!).
- **Descrição Curta (até 80 caracteres)**:
  `Ditado inteligente por voz com IA, gerador de prompts e gravador studio 48kHz.`
- **Descrição Completa**:
  ```text
  NexFlow é o assistente de voz inteligente com IA criado pela Nexbrand para transformar sua fala em textos prontos, prompts estruturados e gravações de áudio com qualidade de estúdio (48 kHz) no seu celular e tablet Android.

  Principais recursos:
  • Ditado de Voz Fiel com IA: Transcreve exatamente o que você fala, pontua automaticamente e remove hesitações sem omitir nenhuma palavra.
  • Modo Prompt por Comando de Voz: Comece falando "Modo prompt..." e transforme qualquer ideia falada em um prompt estruturado completo pronto para usar.
  • Pílula Interativa de 5 Etapas: Feedback visual em tempo real com barras de áudio reativas à sua voz.
  • Roteador Multi-IA Inteligente: Intercala modelos gratuitos via OpenRouter e Groq com suporte a DeepSeek V3, Google Gemini e OpenAI ChatGPT.
  • Gravador Studio WAV 48 kHz: Grave e baixe áudios em WAV 16-bit PCM direto no dispositivo.
  • Integração NexNote: Salve suas falas diretamente como notas sincronizadas na sua conta NexNote.
  ```
- **Política de Privacidade**: O arquivo `mobile-android/www/privacy.html` já inclui a declaração obrigatória do Google Play para uso da permissão `android.permission.RECORD_AUDIO`.
- **Ícone 512x512 para a Play Store**: Já gerado automaticamente em `mobile-android/www/icons/icon-512.png`.
