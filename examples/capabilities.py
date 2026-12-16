from ask_ai import OpenAI

capabilities = OpenAI.declared_capabilities
for name, supported in capabilities.to_dict().items():
    print(f"{name}: {supported}")
