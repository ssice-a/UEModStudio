#pragma once
#include "CoreMinimal.h"
#include "Commandlets/Commandlet.h"
#include "ModHubOptCommandlet.generated.h"

UCLASS()
class UModHubOptCommandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    UModHubOptCommandlet();
    virtual int32 Main(const FString& Params) override;
};
