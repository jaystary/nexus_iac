<#import "template.ftl" as layout>
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("errorTitle")}
    <#elseif section = "form">
        <div id="kc-error-message" class="nexus-status">
            <#if (message.summary)?has_content>
                <p class="instruction nexus-status-message">${message.summary}</p>
            </#if>
            <#if traceId?has_content>
                <p class="instruction nexus-status-meta" id="traceId">${msg("traceIdSupportMessage", traceId)}</p>
            </#if>
            <#if !(skipLink?? && (!skipLink?is_boolean || skipLink)) && (client.baseUrl)?has_content>
                <div class="nexus-status-actions">
                    <a id="backToApplication" class="nx-btn nx-btn-primary" href="${client.baseUrl}">${msg("backToApplication")}</a>
                </div>
            </#if>
        </div>
    </#if>
</@layout.registrationLayout>
