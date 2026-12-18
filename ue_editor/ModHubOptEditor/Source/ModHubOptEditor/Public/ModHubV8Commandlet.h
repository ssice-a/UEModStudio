#pragma once
#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "ModHubV8Commandlet.generated.h"

UCLASS()
class UModHubV8Commandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    UModHubV8Commandlet();
    virtual int32 Main(const FString& Params) override;
};

